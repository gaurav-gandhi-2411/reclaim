from __future__ import annotations

import hashlib
import platform
import shutil
import threading
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from dataclasses import replace as _dataclass_replace
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Literal

import structlog

from reclaim import (
    agent_artifacts,
    anthropic_key_store,
    autoclean_schedule,
    disk_schedule,
    growth_schedule,
    regenerable,
    update_check,
)
from reclaim.ai import cancel as analysis_cancel
from reclaim.ai import category_explainer, presentation
from reclaim.ai.models import AICluster
from reclaim.api import ai_orchestration, exclusions
from reclaim.api.schemas import (
    AIAnalysisStatusOut,
    AIClusterMemberOut,
    AISuggestionOut,
    AISuggestionsResponse,
    AITrackSkipOut,
    AnthropicKeyStatusResponse,
    ApplyRequest,
    ApplyResponse,
    ApplyStatusOut,
    AutoCleanSettingOut,
    CandidateOut,
    CandidatesResponse,
    CandidatesWarmStatusOut,
    CategoryBreakdownOut,
    CategoryCardOut,
    CategoryExplanationResponse,
    CategorySettingOut,
    DiagnosticsResponse,
    DuplicateClusterOut,
    DuplicateClusterReviewOut,
    DuplicateClusterReviewResponse,
    DuplicateMemberOut,
    ExclusionChangeOut,
    ExclusionOut,
    ExclusionsOut,
    FirstRunStatusResponse,
    FixedDrivesResponse,
    GrowthAlertSettingOut,
    ItemApplyResultOut,
    KeptCopyOut,
    ModeStatusResponse,
    NotificationsSettingOut,
    OneClickCleanSummaryResponse,
    OneClickGroupOut,
    PowerModeRequest,
    QuarantineBatchOut,
    QuarantineItemOut,
    QuarantineListResponse,
    RecoveryItemOut,
    RecoveryStatusResponse,
    RegenerableCleanResponse,
    RegenerableItemOut,
    RegenerableStartResponse,
    RegenerableStatusResponse,
    RestoreItemOut,
    RestoreResponse,
    RestoreStatusOut,
    ScanStatusOut,
    SetAnthropicKeyRequest,
    SettingsResponse,
    SuggestedScanRootOut,
    SuggestedScanRootsResponse,
    SummaryResponse,
    TestAnthropicKeyRequest,
    TestAnthropicKeyResponse,
    TreemapNodeOut,
    TreemapResponse,
    UpdateCheckResponse,
    category_label,
    format_bytes,
    plain_language_category,
)
from reclaim.api.state import (
    AIAnalysisStatus,
    ApplyStatus,
    AppState,
    CandidatesWarmSourceLiteral,
    CandidatesWarmStatus,
    CandidatesWarmStatusLiteral,
    RestoreStatus,
    ScanStatus,
)
from reclaim.branding import PRODUCT_NAME
from reclaim.config import (
    CategoriesConfig,
    add_excluded_folder,
    listed_exclusions,
    plain_folder,
    remove_excluded_folder,
    set_autoclean_enabled,
    set_category_enabled,
    set_growth_alert_enabled,
    set_notifications_enabled,
)
from reclaim.dedup import (
    DedupCancelled,
    cluster_needs_manual_review,
    find_duplicate_clusters,
    generate_duplicate_candidates,
)
from reclaim.detectors import generate_candidates
from reclaim.drives import list_fixed_drives
from reclaim.exclusion_watch import (
    ExclusionWatch,
    ScanStop,
    collapse_newly_excluded,
    scan_stopped_message,
    stop_duplicate_check,
)
from reclaim.executor import (
    BatchApplyReport,
    QuarantineManifestEntry,
    QuarantineMethod,
    RestoreReport,
    SafeModeViolationError,
    apply_batch,
    incomplete_copy_note,
    read_manifest_entries,
    resolve_restorable_entries,
    restore_batch,
)
from reclaim.first_run import acknowledge as acknowledge_first_run
from reclaim.first_run import is_acknowledged as first_run_is_acknowledged
from reclaim.index import InaccessibleSummary, ScanIndex
from reclaim.mode import (
    REQUIRED_POWER_MODE_CONFIRMATION,
    switch_to_power_mode,
    switch_to_safe_mode,
)
from reclaim.models import (
    SAFE_MODE_FORCED_OFF_CATEGORY_GROUPS,
    Candidate,
    DuplicateCluster,
    FileRecord,
    Mode,
    Tier,
    Verdict,
    is_below_opaque_dir,
)
from reclaim.preflight import check_identity_unchanged_since_scan, check_within_allowed_scope
from reclaim.reconciliation import NotAVolumeRootError, compute_disk_reconciliation, is_volume_root
from reclaim.recovery import compute_reconciliation, cut_off_worktrees
from reclaim.safety import SafetyValidator
from reclaim.safety_env import assert_not_real_profile_under_pytest
from reclaim.scanner import (
    GitRepoCache,
    absolute_root,
    build_record_for_path,
    count_entries_fast,
    scan_tree,
)
from reclaim.thread_priority import BackgroundScope, set_background_mode

logger = structlog.get_logger(__name__)

_TIER_SELECTIONS: dict[str, frozenset[Tier]] = {
    "A": frozenset({Tier.A}),
    "B": frozenset({Tier.B}),
    "both": frozenset({Tier.A, Tier.B}),
}


# AN5 (2026-08-23 audit): live-reproduced against a real running server -- a confirmed outside-
# home scan used to authorize its ENTIRE root, indefinitely, for the rest of that server
# process's lifetime: a file created under that root minutes (or hours) after the scan
# completed, never seen by the scan and never part of any candidate the user reviewed, was
# still treated as in-scope for a later apply. `state.scan_status.root` is a standing signal
# with no natural expiry of its own (it's cleared only by another scan starting/completing, not
# by time passing), so a long-lived process that did one legitimate outside-home scan hours ago
# kept blanket apply access to that whole subtree ever since. This TTL is the time-bound half of
# the fix; `_build_user_selected_candidate`'s scan-index-membership check is the breadth-bound
# half (a fresh-but-never-scanned file under the same root still isn't authorized).
#
# 30 minutes is a judgment call, not a measurement: generous enough to cover a real scan-review-
# select-apply workflow (a human reading through AI Suggestions/Review Queue results before
# committing to an apply), short enough that the window closes well within a single sitting
# rather than surviving to an unrelated visit hours later. Revisit if real usage shows either
# edge is wrong.
_OUTSIDE_HOME_SCAN_SCOPE_TTL_SECONDS = 30 * 60


def resolve_allowed_apply_roots(
    state: AppState, *, home: Path | None = None, now: float | None = None
) -> list[Path]:
    """AE1: the invoking user's own profile, plus -- when the CURRENT scan's tracked root is set,
    sits outside it, and completed within `_OUTSIDE_HOME_SCAN_SCOPE_TTL_SECONDS` (AN5) -- that
    root too. This IS the "explicitly opted-in" signal `preflight.check_within_allowed_scope`'s
    module comment refers to: `user_scan_roots` (PR #47) already requires an explicit
    confirmation dialog before any scan reaches outside `Path.home()`, so `state.scan_status.root`
    being a non-home root at all only happens when the invoking user already went through that
    confirmation for THIS session's scan -- no separate flag needed. AN5 narrows how long that
    opt-in stays live: root-containment alone was proven (live, against a real server) to grant
    apply access to arbitrary later content under that root, not just what the scan actually
    found -- see this function's own module-level comment above and
    `_build_user_selected_candidate`'s scan-index-membership check for the other half of the fix.

    Deliberately does NOT look at anything persisted (an old scan's root, a config default) --
    only the live, current-process `state.scan_status.root`, which is `None` on a fresh server
    start regardless of what a PREVIOUS process's scan (or a scan from before PR #47 shipped)
    left sitting in the persisted index. This is exactly what makes this fix close the real,
    live-reproduced gap: a `ReclaimSmokeTest` profile with an old pre-#47 whole-drive-scan index
    still persisted has `scan_status.root is None` on every fresh server start, so its
    out-of-home candidates are excluded here regardless of how they got into the index.

    `home`/`now` are injectable for tests, same convention `user_scan_roots`/`suggested_scan_roots`
    already use.
    """
    resolved_home = home if home is not None else Path.home()
    resolved_now = now if now is not None else time.time()
    roots = [resolved_home]
    scan_root = state.scan_status.root
    # `finished_at` is `None` while a scan is still running -- fall back to `started_at` so an
    # in-progress scan's root is still usable (a real mid-scan Review Queue apply against partial
    # results), while an abnormally long-running scan still eventually ages out rather than
    # granting an unbounded window just by never finishing.
    scan_reference_time = state.scan_status.finished_at or state.scan_status.started_at
    if (
        scan_root is not None
        and scan_reference_time is not None
        and (resolved_now - scan_reference_time) <= _OUTSIDE_HOME_SCAN_SCOPE_TTL_SECONDS
        and not check_within_allowed_scope(scan_root, allowed_roots=[resolved_home])
    ):
        roots.append(scan_root)
    return roots


def _all_candidates(
    index: ScanIndex,
    state: AppState,
    *,
    checkpoint: Callable[[], None] | None = None,
    worker_initializer: Callable[[], None] | None = None,
    clusters_out: list[DuplicateCluster] | None = None,
) -> list[Candidate]:
    """Combined detector + exact-duplicate candidate list — the same two-function contract
    `cli.py::_run_apply` already uses, just orchestrated for the API layer instead.

    Uses `state.effective_config` (mode-resolved fresh on every call), never `state.config`
    directly — see `AppState.effective_config`'s docstring.

    AE1: filtered to `resolve_allowed_apply_roots(state)` before returning -- this is the SAME
    choke point `build_summary`, `build_treemap`, `list_candidates`, `build_one_click_summary`,
    and apply-selection all draw from (via `_cached_all_candidates` below), so a candidate outside
    the invoking user's scope never reaches any of them: not counted in summary totals, not shown
    in the treemap or review queue, never offered by "Clean these now" — not merely skipped
    silently at apply time. `apply_batch` ALSO independently re-checks scope at the actual
    mutation choke point (defense in depth, same two-layer posture this function's own callers
    already use for the direct-delete safety re-check) -- a hypothetical future caller that builds
    a candidate list some other way is still protected there.

    UNCACHED — this is the expensive pass `_cached_all_candidates` below memoizes per scan
    generation. Call sites that need every candidate for the CURRENT scan should go through that
    wrapper instead; call this directly only when scoping to a smaller universe already avoids
    the cost (see `resolve_apply_selection`'s `request.paths is not None` branch).

    `checkpoint` (ADR-0040) is called before the detector stage, between it and the duplicate
    stage and, via `find_duplicate_clusters`, at every dedup batch boundary; it may raise
    `DedupCancelled`, in which case nothing is returned (and `_cached_all_candidates` caches
    nothing). `worker_initializer` runs in each hashing pool thread.

    `clusters_out` (out-param, like `find_duplicate_clusters`'s `skips`): when given, the
    duplicate clusters computed here are `extend`ed into it. Clusters are computed exactly ONCE
    per call and handed to `generate_duplicate_candidates(clusters=...)`, so a caller that also
    needs them (the cluster review endpoint, via `_cached_all_candidates`) never needs a second
    whole-index dedup pass."""
    # ADR-0059: nothing of a folder excluded since is read, shown or cached
    checkpoint = stop_duplicate_check(exclusions.watch_for_computing(state), checkpoint)
    config = state.effective_config
    checkpoint()
    candidates = generate_candidates(index, config, state.safety)
    checkpoint()
    clusters = find_duplicate_clusters(
        index,
        min_reclaim_bytes=config.categories.duplicates.min_reclaim_bytes,
        exclusion_patterns=state.safety.exclusion_patterns,
        checkpoint=checkpoint,
        worker_initializer=worker_initializer,
    )
    if clusters_out is not None:
        clusters_out.extend(clusters)
    candidates += generate_duplicate_candidates(index, config, state.safety, clusters=clusters)
    checkpoint()
    allowed_roots = resolve_allowed_apply_roots(state)
    return [
        c for c in candidates if check_within_allowed_scope(c.path, allowed_roots=allowed_roots)
    ]


def _candidates_cache_key(state: AppState) -> tuple[int, str, str, tuple[str, ...]]:
    """Everything the cached candidate list is a pure function of, other than the index itself
    (which only changes when a scan completes, i.e. `scan_generation`).

    Computed FRESH on every cache read/warm-check -- never stored on a mutation path -- so a
    trigger that nobody remembered to wire an invalidation call into still misses the cache
    instead of serving it stale (the #43 failure class: a category toggle changed what
    `_all_candidates` would return but the cache was keyed only on `scan_generation`, so the
    dashboard kept serving pre-toggle tiers). Components:

    - `scan_generation`: a completed scan changed the index.
    - `live_mode`: re-read from the mode log (it can be switched by `POST /api/mode/*` or by
      another process via the CLI); SAFE forces tiers to B and dangerous categories off.
    - a digest of `effective_config` (mode-resolved): any category enable/disable, min-age,
      retention, threshold, safety-list or other setting change, and a config reload.
    - `resolve_allowed_apply_roots`: the scope filter is baked into the cached list, and the
      outside-home scan root's opt-in window expires with time (AN5).
    """
    config_digest = hashlib.blake2b(
        state.effective_config.model_dump_json().encode("utf-8"), digest_size=16
    ).hexdigest()
    return (
        state.scan_generation,
        state.live_mode.value,
        config_digest,
        tuple(str(r) for r in resolve_allowed_apply_roots(state)),
    )


def _cached_all_candidates(
    index: ScanIndex,
    state: AppState,
    *,
    checkpoint: Callable[[], None] | None = None,
    worker_initializer: Callable[[], None] | None = None,
) -> list[Candidate]:
    """Cached, concurrency-guarded wrapper around `_all_candidates` (perf/dedup-cache,
    docs/AUDIT-2026-08.md P0-3) — every call site that needs the full candidate universe for the
    CURRENT scan (`build_summary`, `build_treemap`, `list_candidates`,
    `build_one_click_summary`, and `resolve_apply_selection`'s blanket-apply AND (when warm)
    path-scoped paths) should call this instead of `_all_candidates` directly.

    Keyed by `_candidates_cache_key` (scan generation + live mode + effective-config digest +
    allowed roots), not `scan_generation` alone -- see that function for why.

    `state.candidates_cache_lock` is held across the ENTIRE compute-or-fetch critical section,
    deliberately — a second caller racing the first for the same key blocks on the
    lock rather than starting its own redundant whole-index BLAKE3 hash pass, and sees the first
    caller's now-cached result the moment it acquires the lock. See `AppState.candidates_cache`'s
    docstring for why this is a dedicated lock rather than `state.lock`.
    """
    with state.candidates_cache_lock:
        key = _candidates_cache_key(state)
        if (
            state.candidates_cache is not None
            and state.candidates_clusters_cache is not None
            and state.candidates_cache_key == key
        ):
            return state.candidates_cache
        # A cancelled compute raises out of here BEFORE the assignments below, so a cancelled or
        # failed warm-up never leaves partial candidates, clusters (or a warm key) behind
        # (ADR-0040). Candidates and clusters are assigned together, under the same lock/key.
        clusters: list[DuplicateCluster] = []
        if checkpoint is None and worker_initializer is None:
            candidates = _all_candidates(index, state, clusters_out=clusters)
        else:
            candidates = _all_candidates(
                index,
                state,
                checkpoint=checkpoint,
                worker_initializer=worker_initializer,
                clusters_out=clusters,
            )
        state.candidates_cache = candidates
        state.candidates_clusters_cache = clusters
        state.candidates_cache_generation = key[0]
        state.candidates_cache_key = key
        return candidates


class CandidatesNotWarmError(RuntimeError):
    """Raised by `resolve_apply_selection`'s blanket-apply branch (fix/apply-warm-check) when the
    candidates cache is cold — a caller must warm it first via `POST /api/candidates/warm` +
    `GET /api/candidates/warm-status` (same as `GET /api/summary`'s own `ensureCandidatesWarm`
    frontend flow) rather than have this function block synchronously.

    Before this: `resolve_apply_selection` is called synchronously from `POST /api/apply`'s route
    handler BEFORE `state.apply_status` is ever set to "running" (see routes.py's `apply`) -- so a
    blanket apply racing an in-flight `run_candidates_warm` job blocked on `candidates_cache_lock`
    for that job's ENTIRE remaining duration (confirmed live: 13+ minutes on a first-time
    ~1M-entry index), with `GET /api/apply/status` reporting "idle" the whole time since the
    status write it's waiting to observe never happens until this call returns. AE3 fixed exactly
    this failure shape for `GET /api/summary` (`ensureCandidatesWarm`) but never extended it to
    this call site -- the same class of bug AE3 exists to prevent, just at a different choke
    point.

    `stale_reason` (additive): "cold" | "scan" | "mode" | "config" | "scope" | "computing" -- why
    the cache is not usable, for the 409 body and the dashboard's inert-text notice."""

    def __init__(self, message: str, *, stale_reason: str | None = None) -> None:
        super().__init__(message)
        self.stale_reason = stale_reason


def is_candidates_cache_warm(state: AppState) -> bool:
    """AE3: true iff `_cached_all_candidates` would return WITHOUT recomputing anything right
    now — the same freshness check that function makes internally, exposed so a route handler
    can decide whether to call it directly (fast) or kick off a background warm-up first
    (`run_candidates_warm` below) instead of blocking the request thread.

    NON-blocking acquire, deliberately: `candidates_cache_lock` is held across the ENTIRE
    compute-or-fetch critical section by design (see `_cached_all_candidates`'s docstring) — a
    plain `with state.candidates_cache_lock:` here would make THIS "is it fast to proceed?"
    check itself block for the full duration of any in-flight compute, which is exactly the
    hang `resolve_apply_selection`'s CandidatesNotWarmError branch (fix/apply-warm-check) exists
    to avoid. A lock currently held by someone else means a compute is genuinely in progress,
    which is itself a valid "not warm" answer -- no need to wait for it to find that out."""
    if not state.candidates_cache_lock.acquire(blocking=False):
        return False
    try:
        # The clusters are part of "warm": candidates cached without them (only possible by
        # direct assignment) would otherwise leave the review endpoint at 409 "computing" forever.
        return (
            state.candidates_cache is not None
            and state.candidates_clusters_cache is not None
            and state.candidates_cache_key == _candidates_cache_key(state)
        )
    finally:
        state.candidates_cache_lock.release()


_CACHE_KEY_COMPONENTS = ("scan", "mode", "config", "scope")


def candidates_cache_stale_reason(state: AppState) -> str | None:
    """None when the cached candidate list is valid for the CURRENT state, else the first key
    component that differs from what the cache was built under: "scan" | "mode" | "config" |
    "scope" (checked in that order -- a mode switch also changes the mode-resolved config
    digest, and the more specific cause wins), or "cold" when nothing is cached at all.

    Cheap by construction: recomputes only `_candidates_cache_key` (a mode-log read, one JSON
    dump + hash of the config, the allowed-roots resolution) and never runs a detector. Takes no
    lock -- it reads the two cache attributes once; a compute racing this call is reported by the
    caller's own "computing" status, never by this function."""
    cached_key = state.candidates_cache_key
    if cached_key is None:
        return "cold"
    current = _candidates_cache_key(state)
    for name, was, now in zip(_CACHE_KEY_COMPONENTS, cached_key, current, strict=True):
        if was != now:
            return name
    # Same key but an explicit invalidation dropped the list (the category-toggle handler does
    # this, leaving the old key behind) -- the key diff above names the real cause when it can.
    cold = state.candidates_cache is None or state.candidates_clusters_cache is None
    return "cold" if cold else None


def require_warm_candidates(state: AppState) -> None:
    """Raise `CandidatesNotWarmError` unless `_cached_all_candidates` would return instantly.

    Called by every request-path reader of the candidate cache (summary, treemap, candidates
    list, one-click summary) right before it reads, so a cold OR stale cache (mode switch,
    category toggle, new scan, scope change -- `candidates_cache_stale_reason`) is reported
    ("not warm yet, warm-up started") instead of silently blocking the request thread for the
    minutes `generate_candidates` + duplicate hashing can take on a large index. Never runs a
    detector itself. The message names the stale cause for the UI to show as inert text."""
    if is_candidates_cache_warm(state):
        return
    reason = candidates_cache_stale_reason(state) or "computing"
    raise CandidatesNotWarmError(
        f"the candidates cache is not warm yet (reason: {reason}) -- a warm-up has been "
        "started; poll GET /api/candidates/warm-status until status is 'ready', then retry",
        stale_reason=reason,
    )


WarmBeginOutcome = Literal["started", "promoted", "already_running", "refused"]


def begin_candidates_warm(
    state: AppState, *, source: CandidatesWarmSourceLiteral, refuse_during_scan: bool = False
) -> tuple[WarmBeginOutcome, CandidatesWarmStatus]:
    """THE single-flight check-and-set for every warm-up start (on-demand route, the 409 courtesy
    kick, the post-scan auto-start, the dashboard-start auto-start), under `state.lock`. Returns
    `(outcome, status snapshot)`:

    - "started": no warm-up was computing; one is now marked "computing" (cancel event cleared)
      and the CALLER must schedule `run_candidates_warm`.
    - "promoted": a "user" request arrived while an "auto" run was computing -- no second run is
      started; the auto run is marked `promoted` so its worker leaves OS background mode at the
      next batch boundary (best effort: a batch already in flight finishes at low priority).
    - "already_running": a warm-up is computing (a second "user" kick on a user run, any "auto"
      while another is running, or a user request while a cancel is pending).
    - "refused": `refuse_during_scan` and a scan is running (warm AFTER a scan, not during it).
    """
    with state.lock:
        current = state.candidates_warm_status
        if refuse_during_scan and state.scan_status.status == "running":
            return "refused", current
        if current.status == "computing":
            if source == "user" and current.source == "auto" and not current.cancel_requested:
                if not current.promoted:
                    state.candidates_warm_status = _dataclass_replace(current, promoted=True)
                return "promoted", state.candidates_warm_status
            return "already_running", current
        state.candidates_warm_cancel_event.clear()
        state.candidates_warm_status = CandidatesWarmStatus(
            status="computing",
            scan_generation=state.scan_generation,
            started_at=time.time(),
            source=source,
        )
        return "started", state.candidates_warm_status


def cancel_candidates_warm_locked(state: AppState) -> None:
    """Request a cooperative stop of a computing warm-up. CALLER HOLDS `state.lock`. A no-op when
    nothing is computing. The status turns "cancelled" when the worker reaches its next batch
    boundary (until then `cancel_requested` is true); hashes already committed stay."""
    status = state.candidates_warm_status
    if status.status != "computing":
        return
    state.candidates_warm_cancel_event.set()
    state.candidates_warm_status = _dataclass_replace(status, cancel_requested=True)


def cancel_candidates_warm(state: AppState) -> CandidatesWarmStatus:
    """`POST /api/candidates/warm/cancel`: idempotent; returns the current status either way."""
    with state.lock:
        cancel_candidates_warm_locked(state)
        return state.candidates_warm_status


_WARM_BUSY_TIMEOUT_MS = 60_000


def _precompute_summary_caches(
    index: ScanIndex, state: AppState, checkpoint: Callable[[], None]
) -> None:
    """Pays `/api/summary`'s two whole-index aggregates (the physical-size totals, whole index and
    the scanned volume) at the end of a warm-up, so the first summary after "ready" is a cache hit.
    Measured on the owner's 7.7 GB index: the first summary after a finished warm-up took 24.1 s
    and outlasted the page's 30 s wait. Best effort: a failure only means the first summary
    computes them itself, as before. A cancel seen here only skips the precompute: the candidates
    cache is already warm, so the warm-up still ends "ready" rather than "cancelled"."""
    try:
        checkpoint()
        if index.has_any_records():
            cached_physical_size_bytes(index, state)
            _reconciliation_fields(index, state)
    except DedupCancelled:
        logger.info("api.summary_precompute_skipped_cancelled")
    except Exception as exc:  # broad on purpose: never turn a finished warm-up into a failed one
        logger.warning("api.summary_precompute_failed", error=str(exc))


def run_candidates_warm(state: AppState) -> None:
    """AE3 background-task body for `POST /api/candidates/warm`: computes `_all_candidates` (the
    real, potentially multi-minute cost — see `CandidatesWarmStatus`'s docstring) off the request
    thread, via Starlette's worker-thread pool (same dispatch `run_scan`/`run_apply` already use
    for their own background bodies). `state.lock` guards `candidates_warm_status` reads/writes
    against a concurrent `GET /api/candidates/warm-status` poll, same convention every other
    status dataclass in this module already follows.

    Deliberately does NOT itself decide whether a warm-up is needed or already running — every
    starter goes through `begin_candidates_warm` (the single-flight check-and-set, under
    `state.lock`) BEFORE scheduling this (same reasoning `POST /api/scan`'s own route handler
    documents for why `cancel_scan_event` is cleared there and not here: a client polling
    immediately after the response could otherwise race this function's own "mark as computing"
    step).

    ADR-0040: an "auto" run (source stamped by `begin_candidates_warm`) executes in Windows
    background mode -- on THIS thread (detectors, cluster assembly) and in every hashing pool
    thread (`worker_initializer`; the pool is where the file reads happen). `promoted` (a user
    asked for the result meanwhile) ends it: this thread leaves at the next batch boundary and
    pool threads started afterwards never enter it. A cancel (`candidates_warm_cancel_event`) is
    observed at the same boundaries: status becomes "cancelled", the cache is NOT marked warm,
    and committed hashes stay for the next run to reuse.
    """
    low_priority = state.candidates_warm_status.source == "auto"
    scope = BackgroundScope(state.background_mode_setter)

    def checkpoint() -> None:
        if state.candidates_warm_cancel_event.is_set():
            raise DedupCancelled
        # Lock-free read of one bool on a dataclass that is replaced, never mutated: atomic in
        # CPython, and this runs on the hot batch path.
        if scope.active and state.candidates_warm_status.promoted:
            scope.leave()

    def worker_initializer() -> None:
        # Pool threads end (and with them background mode) when their window's pool shuts down.
        if not state.candidates_warm_status.promoted:
            set_background_mode(True, state.background_mode_setter)

    finished = False

    def finish(status: CandidatesWarmStatusLiteral, error: str | None = None) -> None:
        nonlocal finished
        finished = True
        with state.lock:
            state.candidates_warm_status = _dataclass_replace(
                state.candidates_warm_status,
                status=status,
                scan_generation=state.scan_generation,
                finished_at=time.time(),
                error=error,
                cancel_requested=False,
            )

    try:
        if low_priority:
            scope.enter()
        # Long busy timeout: this connection's hash flushes are the writes that can meet another
        # writer (see `ScanIndex.__init__`); ten times the sqlite3 default, plus a bounded retry
        # in `ScanIndex._flush_hash_rows`.
        with ScanIndex(state.db_path, busy_timeout_ms=_WARM_BUSY_TIMEOUT_MS) as index:
            _cached_all_candidates(
                index,
                state,
                checkpoint=checkpoint,
                worker_initializer=worker_initializer if low_priority else None,
            )
        # A second, read-only connection AFTER the first closed: that close checkpoints the WAL
        # and moves the index files' stat signature, which keys the physical-size cache.
        with ScanIndex(state.db_path) as index:
            _precompute_summary_caches(index, state, checkpoint)
        finish("ready")
    except DedupCancelled:
        logger.info("api.candidates_warm_cancelled")
        finish("cancelled")
        return
    except Exception as exc:  # broad on purpose: a background-task exception must surface via
        # the status endpoint, never crash silently into Starlette's background-task machinery —
        # same posture `run_apply`/`run_scan` already use for their own background bodies.
        # exc_info: the 2026-10-08 incident left only `database table is locked` in the log, with
        # no traceback and the real error masked; the full traceback is the diagnosis.
        logger.warning("api.candidates_warm_failed", error=str(exc), exc_info=True)
        finish("failed", str(exc))
        return
    finally:
        scope.leave()
        if not finished:
            # A BaseException (SystemExit, KeyboardInterrupt, ...) skipped every handler above.
            # Never leave "computing" behind: every reader would 409 and POST /warm would refuse
            # until restart. The BaseException itself keeps propagating.
            finish("failed", "warm-up aborted before completing")


def _spawn_daemon_thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, name="candidates-warm", daemon=True).start()


def start_auto_warm(state: AppState) -> bool:
    """Start an "auto" warm-up now if `[dedup] warm_after_scan` is on, no scan is running, the
    candidates cache is not already warm, and none is already computing. True iff one started."""
    if not state.config.dedup.warm_after_scan or state.config_problem or state.collapse_pending:
        return False
    if candidates_cache_stale_reason(state) is None:
        return False
    outcome, _ = begin_candidates_warm(state, source="auto", refuse_during_scan=True)
    if outcome != "started":
        return False
    spawn = state.warm_spawner or _spawn_daemon_thread
    try:
        spawn(lambda: run_candidates_warm(state))
    except Exception as exc:  # e.g. cannot start a thread: never leave status "computing"
        logger.warning("api.candidates_warm_spawn_failed", error=str(exc))
        with state.lock:
            state.candidates_warm_status = _dataclass_replace(
                state.candidates_warm_status,
                status="failed",
                finished_at=time.time(),
                error=str(exc),
            )
        return False
    return True


def scan_roots_cover_home(roots: Sequence[Path], *, home: Path | None = None) -> bool:
    """True iff any scanned root IS the user's profile or an ancestor of it (a drive root): the
    "full scan" definition for the post-scan warm-up. A scan of one subfolder (Downloads, a
    project) is scoped -- it does not refresh enough of the index to justify an hour of hashing.
    Compared case-insensitively on path parts (Windows)."""
    home_parts = [part.lower() for part in (home if home is not None else Path.home()).parts]
    for root in roots:
        # A relative root ('.', '', 'sub') has no anchor to compare: `.parts == ()` would make the
        # prefix test vacuously true and a scoped scan would look like a full one. Never covers.
        if not root.is_absolute():
            continue
        root_parts = [part.lower() for part in root.parts]
        if home_parts[: len(root_parts)] == root_parts:
            return True
    return False


def auto_warm_after_scan(
    state: AppState, roots: Sequence[Path], *, home: Path | None = None
) -> bool:
    """`run_scan`'s success hook (ADR-0040). Never raises: a failure here must not turn a good
    scan into a failed one."""
    try:
        if not scan_roots_cover_home(roots, home=home):
            logger.info("api.candidates_auto_warm_skipped", reason="scoped_scan")
            return False
        return start_auto_warm(state)
    except Exception as exc:  # see docstring
        logger.warning("api.candidates_auto_warm_error", error=str(exc))
        return False


def schedule_startup_warm(state: AppState) -> None:
    """One-shot, after `state.startup_warm_delay_seconds` (so startup itself is not slowed): warm
    the cold cache from the persisted index. No-op when `[dedup] warm_after_scan` is off."""
    if not state.config.dedup.warm_after_scan:
        return
    timer = threading.Timer(state.startup_warm_delay_seconds, _startup_warm_tick, args=(state,))
    timer.daemon = True
    state.startup_warm_timer = timer
    timer.start()


def _startup_warm_tick(state: AppState) -> None:
    try:
        # no request has done it yet: the file, and a tidy-up an earlier run left
        exclusions.refresh_and_check(state, "index")
        with ScanIndex(state.db_path) as index:
            has_records = index.has_any_records()
        if has_records:
            start_auto_warm(state)
    except Exception as exc:  # a timer thread must not die noisily; the on-demand path remains
        logger.warning("api.candidates_startup_warm_error", error=str(exc))


def shutdown_candidates_warm(state: AppState) -> None:
    """App shutdown: drop the pending startup timer and cancel a running warm-up so the process
    exits promptly (the worker is a daemon thread; it stops at its next batch boundary)."""
    timer = state.startup_warm_timer
    if timer is not None:
        timer.cancel()
    cancel_candidates_warm(state)


def to_candidates_warm_status_out(
    status: CandidatesWarmStatus, *, stale_reason: str | None = None
) -> CandidatesWarmStatusOut:
    """`stale_reason` (from `candidates_cache_stale_reason`) turns a stored "ready" into "stale":
    the stored status only records that SOME warm-up finished, not that its result still matches
    the current scan/mode/config/scope (the mode-switch gap: "ready" while the key was cold)."""
    if status.status == "ready" and stale_reason is not None:
        out_status = "stale"
    else:
        out_status, stale_reason = status.status, None
    elapsed_seconds = None
    if status.started_at is not None:
        end = status.finished_at if status.finished_at is not None else time.time()
        elapsed_seconds = end - status.started_at
    return CandidatesWarmStatusOut(
        status=out_status,
        started_at=status.started_at,
        finished_at=status.finished_at,
        elapsed_seconds=elapsed_seconds,
        error=status.error,
        stale_reason=stale_reason,
        source=status.source,
        promoted=status.promoted,
        cancel_requested=status.cancel_requested,
    )


# --- Scan --------------------------------------------------------------------------------


def suggested_scan_roots(*, home: Path | None = None) -> SuggestedScanRootsResponse:
    """Server-resolved default scan-root suggestions (Downloads, home folder) for the dashboard's
    quick-pick scan buttons — non-technical users can't be expected to type a path, so this
    fills in the common cases while the free-text `#scan-path` input stays available for
    advanced use. `home` is injectable for tests; production callers always resolve it fresh
    (never cached) since this reads real filesystem state, not app state.

    Only ever suggests a folder that demonstrably exists on THIS machine right now — a
    suggestion whose folder doesn't exist is omitted entirely (not shown disabled), since a
    profile with no Downloads folder has nothing useful to click there anyway."""
    resolved_home = home if home is not None else Path.home()
    candidates = (
        ("Downloads", resolved_home / "Downloads"),
        ("Home folder", resolved_home),
    )
    roots = [
        SuggestedScanRootOut(label=label, path=path.as_posix())
        for label, path in candidates
        if path.is_dir()
    ]
    return SuggestedScanRootsResponse(roots=roots)


def fixed_drives() -> FixedDrivesResponse:
    """Backs `GET /api/scan/fixed-drives` -- every locally-attached fixed drive on this machine,
    so SIMPLE mode's explicit "scan the whole drive" opt-in (P0 fix, 2026-08-22 -- see
    `user_scan_roots`'s docstring: no longer the default) can show what's about to be scanned
    before the user commits (full-drive-scan-eta). Propagates
    `reclaim.drives.NoFixedDrivesFoundError` straight through -- the route layer converts it to a
    500, same posture `SafeModeViolationError` gets in `apply`."""
    return FixedDrivesResponse(drives=[d.as_posix() for d in list_fixed_drives()])


def user_scan_roots(*, home: Path | None = None) -> list[Path]:
    """P0 fix (2026-08-22 real-disk finding): the invoking user's own profile (`Path.home()`) --
    SIMPLE mode's default "Clean My Computer" action (`POST /api/scan/my-files`) scans ONLY this,
    never `list_fixed_drives()`'s whole-volume enumeration.

    Background: a real smoke-test scan by a non-admin local account on a real multi-project dev
    machine, run through what was then the SIMPLE-mode default (a full-drive scan from the
    volume root), classified 13,927 of 13,991 `dev_artifacts` candidates as belonging to OTHER
    users' profile directories -- reachable and deletable only because of broad ACLs granting
    Modify rights at the volume root, not because the scanning user had any legitimate claim on
    that content. Only agent-level discipline (not the product itself) prevented an actual
    deletion during that smoke test. `list_fixed_drives()`'s volume-root traversal is real and
    still useful (a deliberate, separately-surfaced "scan the whole drive" opt-in -- see
    `POST /api/scan/full-drive`), but it must never again be what a single click reaches by
    default.

    Every existing detector default that needs to look outside a literal `%USERPROFILE%\\...`
    path (package/model caches under `%LOCALAPPDATA%`, `.conda`, `.m2`, `.gradle`, temp roots --
    see `config.py`'s `_default_*_paths` helpers) already resolves those paths from
    `%USERPROFILE%`/`%LOCALAPPDATA%`, both of which sit INSIDE the user's own profile tree --
    scanning `Path.home()` alone already reaches every one of them; nothing needs widening past
    it for SIMPLE mode's default candidate categories to keep working.

    `home` is injectable for tests, mirroring `suggested_scan_roots`'s own convention -- a
    production caller always resolves it fresh (never cached), since a scan root is real,
    per-request filesystem state, not something safe to memoize across requests/users.
    """
    resolved_home = home if home is not None else Path.home()
    return [resolved_home]


def fixed_drive_roots() -> list[Path]:
    """Same enumeration as `fixed_drives()`, as raw `Path` objects for `run_scan`'s `roots`
    parameter rather than the API response's string shape. Kept as its own thin function (rather
    than having `POST /api/scan/full-drive` reuse `fixed_drives()` and re-parse the response)
    so a test can monkeypatch just `reclaim.drives.list_fixed_drives` and have both this and
    `fixed_drives()` pick up the fixture roots identically."""
    return list_fixed_drives()


def to_scan_status_out(status: ScanStatus) -> ScanStatusOut:
    return ScanStatusOut(
        status=status.status,
        root=status.root.as_posix() if status.root is not None else None,
        started_at=status.started_at,
        finished_at=status.finished_at,
        error=status.error,
        dirs_visited=status.dirs_visited,
        entries_total=status.entries_total,
        files_written=status.files_written,
        files_unchanged=status.files_unchanged,
        files_pruned=status.files_pruned,
        elapsed_seconds=status.elapsed_seconds,
        skipped_unreadable_count=status.skipped_unreadable_count,
        skipped_unreadable_paths=(
            list(status.skipped_unreadable_paths)
            if status.skipped_unreadable_paths is not None
            else None
        ),
        phase=status.phase,
        entries_processed=status.entries_processed,
        entries_estimated_total=status.entries_estimated_total,
        eta_seconds=status.eta_seconds,
        current_drive=status.current_drive,
        drives_total=status.drives_total,
        drives_done=status.drives_done,
    )


# A real rate below this (entries/second) is close enough to zero that trusting it for a
# division would produce a wild, misleading ETA rather than a conservative one -- `None` (no
# estimate yet) is the honest answer at that point, not a number.
_ETA_MIN_RATE_ENTRIES_PER_SECOND = 1e-9


def _compute_eta_seconds(
    entries_processed: int, entries_estimated_total: int | None, elapsed_seconds: float
) -> float | None:
    """Pure ETA-computing function behind `run_scan`'s live `on_progress` callbacks -- extracted
    standalone (matching this codebase's own `_due`-style "pure predicate, cheaply testable"
    convention) rather than inlined in the callback closures.

    `None` whenever an honest estimate isn't yet possible: no `entries_estimated_total` (the
    "estimating" phase hasn't finished yet, or a caller genuinely didn't supply one),
    non-positive `entries_processed`/`elapsed_seconds` (the very first progress tick -- dividing
    by an unstable near-zero rate would produce a wild number, not a conservative one), or a rate
    too close to zero to trust (see `_ETA_MIN_RATE_ENTRIES_PER_SECOND`).

    `entries_estimated_total - entries_processed` going negative (the real walk visited MORE
    than the fast estimate predicted -- a real possibility, since the two passes race against a
    live, mutating filesystem) clamps to `0.0` -- "basically done", never a negative ETA.
    """
    if entries_estimated_total is None or entries_processed <= 0 or elapsed_seconds <= 0:
        return None
    rate = entries_processed / elapsed_seconds
    if rate <= _ETA_MIN_RATE_ENTRIES_PER_SECOND:
        return None
    remaining = entries_estimated_total - entries_processed
    if remaining <= 0:
        return 0.0
    return remaining / rate


# Sample-list cap for `run_scan`'s `skipped_unreadable_paths`, aggregated across every scanned
# root -- mirrors `scanner._SKIPPED_PATHS_SAMPLE_LIMIT`'s own reasoning (the COUNT is always
# exact; only the sample of actual path strings is capped) at this multi-root aggregation layer.
_AGGREGATE_SKIPPED_PATHS_SAMPLE_LIMIT = 20


def _background_error_text(exc: BaseException) -> str:
    """The `error` string a background job records for whatever escaped its body.

    An `Exception` keeps its bare message (the established wording the dashboard already shows).
    A non-`Exception` `BaseException` (the hermetic-test `RealProfileAccessError`, `SystemExit`,
    ...) is prefixed with its class name and capped: a status of "failed" with `error=None` is
    what the UI otherwise shows. No secrets: it is the exception's own message, same as every
    other recorded error."""
    if isinstance(exc, Exception):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"[:300]


def _watch_for_scan(state: AppState) -> ExclusionWatch | None:
    """None when an exclusion being taken into use has cancelled this scan already: it holds the
    lock while it waits for the scan to end."""
    while not state.config_lock.acquire(timeout=0.05):
        if state.cancel_scan_event.is_set():
            return None
    try:
        return exclusions.watch_for_run(state)
    finally:
        state.config_lock.release()


def _tidy_after_scan(state: AppState, watch: ExclusionWatch | None) -> None:
    if watch is not None and not collapse_newly_excluded(state.db_path, watch):
        exclusions.mark_collapse_pending(state)
        state.collapse_pending = True


def run_scan(state: AppState, roots: Sequence[Path], started_at: float) -> None:
    """Background-task body for both `POST /api/scan` (`roots=[the one path]`, `drives_total=1`)
    and `POST /api/scan/full-drive` (`roots=list_fixed_drives()`) -- ONE orchestration path
    underneath both (full-drive-scan-eta), so the two-phase estimate+scan flow and its live ETA
    only ever have one place to be correct. Runs on Starlette's worker-thread pool (sync
    callables passed to `BackgroundTasks.add_task` are dispatched via `run_in_threadpool`), so
    this never blocks the event loop; `state.lock` guards every read/write of `scan_status`
    against a concurrent `GET /api/scan/status` poll from the request-handling thread(s).

    Two phases per root, sequential across roots -- drives are scanned one at a time, never in
    parallel: a single drive's `scan_tree` already fans out across a `ThreadPoolExecutor` of its
    own, so running several drives' worker pools concurrently would only contend with each other
    for no real throughput gain, and keeps this orchestration layer's own progress accounting
    trivially single-threaded.

    (a) "estimating" -- `scanner.count_entries_fast` walks `root` once, stat-free, to derive
        `entries_estimated_total`; its own interval-gated progress callback republishes onto
        `scan_status.entries_processed` so this phase is never silent either, even on a drive
        large enough for the count itself to take several seconds.
    (b) "scanning" -- the real `scanner.scan_tree`, whose `on_progress` callback computes a live
        `eta_seconds` (`_compute_eta_seconds`) from `entries_processed`/`entries_estimated_total`/
        elapsed time and republishes it onto `scan_status` for every `GET /api/scan/status`
        poller.

    `scan_status.root`/`current_drive` mirror whichever root is CURRENTLY active while running,
    so `app.js`'s existing "Scanning {root}…" text stays meaningful for a full-drive scan too,
    with zero frontend changes needed. On completion, `root` is the single scanned path for a
    one-root scan (`drives_total == 1` -- true for both an ordinary single-path scan and a
    full-drive scan that happens to find exactly one fixed drive), or `None` for a genuine
    multi-drive scan -- no single root would be honest to report there, and `build_treemap`
    already treats `root=None` as "has data, nothing to enumerate a subtree of" gracefully (the
    same fallback a fresh-process restart with stale persisted data already exercises).

    `dirs_visited`/`entries_total`/`files_written`/`files_unchanged`/`files_pruned`/
    `elapsed_seconds`/`skipped_unreadable_count`/`skipped_unreadable_paths` are SUMMED across
    every scanned root -- the pre-full-drive-scan single-path contract's exact per-scan meaning
    is preserved when `drives_total == 1` (a sum of one term is that term).

    A failure on any one root aborts the WHOLE scan immediately (`status="failed"`, whatever
    partial aggregate stats accumulated so far are kept, not discarded) -- a real
    `scan_tree`/`count_entries_fast` failure partway through a multi-drive full scan means the
    remaining drives' data would be incomplete anyway, so continuing past it would silently
    under-report free-space math for a scan that looks like it "completed".

    Scan cancellation: `state.cancel_scan_event` (cleared by the route handler before this task
    is ever scheduled -- see `AppState.cancel_scan_event`'s docstring) is threaded into every
    `count_entries_fast`/`scan_tree` call below. A cancellation observed during "estimating"
    stops before that root's real scan phase ever starts; a cancellation observed during
    "scanning" is reported by `scan_tree` itself via `ScanStats.cancelled`. Either way, this
    function stops processing any REMAINING roots (unlike a genuine failure, which also stops
    immediately, a cancellation is not an error -- `status="cancelled"`, `error=None`, and
    whatever partial aggregate stats accumulated so far are kept, same "never discard partial
    progress" posture the failure branch already has).
    """
    roots = [absolute_root(root) for root in roots]
    drives_total = len(roots)

    dirs_visited_total = 0
    entries_total_total = 0
    files_written_total = 0
    files_unchanged_total = 0
    files_pruned_total = 0
    elapsed_seconds_total = 0.0
    skipped_unreadable_count_total = 0
    skipped_unreadable_paths_sample: list[str] = []
    cancelled = False
    # ADR-0059: a change of config.toml stops this scan, whichever process made it
    watch = _watch_for_scan(state)
    stop = state.cancel_scan_event
    if watch is not None:
        stop = ScanStop(watch, state.cancel_scan_event)

    try:
        assert_not_real_profile_under_pytest(state.db_path, operation="create the index directory")
        state.db_path.parent.mkdir(parents=True, exist_ok=True)
        with ScanIndex(state.db_path) as index:
            for drive_index, root in enumerate(roots):
                with state.lock:
                    state.scan_status = _dataclass_replace(
                        state.scan_status,
                        status="running",
                        root=root,
                        started_at=started_at,
                        finished_at=None,
                        error=None,
                        phase="estimating",
                        current_drive=root.as_posix(),
                        drives_total=drives_total,
                        drives_done=drive_index,
                        entries_processed=0,
                        entries_estimated_total=None,
                        eta_seconds=None,
                    )

                def on_count_progress(counted: int, elapsed: float) -> None:
                    with state.lock:
                        state.scan_status = _dataclass_replace(
                            state.scan_status, entries_processed=counted
                        )

                entries_estimated_total = count_entries_fast(
                    root,
                    excluded_patterns=state.safety.exclusion_patterns,
                    on_progress=on_count_progress,
                    cancel_event=stop,
                )

                if stop.is_set():
                    cancelled = True
                    break

                with state.lock:
                    state.scan_status = _dataclass_replace(
                        state.scan_status,
                        phase="scanning",
                        entries_processed=0,
                        entries_estimated_total=entries_estimated_total,
                    )

                def on_scan_progress(
                    processed: int, estimated_total: int | None, elapsed: float
                ) -> None:
                    eta = _compute_eta_seconds(processed, estimated_total, elapsed)
                    with state.lock:
                        state.scan_status = _dataclass_replace(
                            state.scan_status, entries_processed=processed, eta_seconds=eta
                        )

                stats = scan_tree(
                    root,
                    index,
                    incremental=True,
                    on_progress=on_scan_progress,
                    entries_estimated_total=entries_estimated_total,
                    cancel_event=stop,
                    excluded_patterns=state.safety.exclusion_patterns,
                )

                dirs_visited_total += stats.dirs_visited
                entries_total_total += stats.entries_total
                files_written_total += stats.files_written
                files_unchanged_total += stats.files_unchanged
                files_pruned_total += stats.files_pruned
                elapsed_seconds_total += stats.elapsed_seconds
                skipped_unreadable_count_total += stats.skipped_unreadable_count
                remaining_slots = _AGGREGATE_SKIPPED_PATHS_SAMPLE_LIMIT - len(
                    skipped_unreadable_paths_sample
                )
                if remaining_slots > 0:
                    skipped_unreadable_paths_sample.extend(
                        stats.skipped_unreadable_paths[:remaining_slots]
                    )

                with state.lock:
                    state.scan_status = _dataclass_replace(
                        state.scan_status, drives_done=drive_index + 1
                    )

                if stats.cancelled:
                    cancelled = True
                    break
    except BaseException as exc:  # broad on purpose: a background-task exception must surface via
        # the status endpoint, never crash silently into Starlette's background-task machinery.
        # BaseException (not Exception): a refusal such as `RealProfileAccessError` must not leave
        # "running" behind; it is recorded as failed below and then re-raised.
        logger.warning(
            "api.scan_failed", roots=[str(r) for r in roots], error=_background_error_text(exc)
        )
        _tidy_after_scan(state, watch)
        with state.lock:
            state.scan_status = ScanStatus(
                status="failed",
                root=state.scan_status.root,
                started_at=started_at,
                finished_at=time.time(),
                error=_background_error_text(exc),
                dirs_visited=dirs_visited_total,
                entries_total=entries_total_total,
                files_written=files_written_total,
                files_unchanged=files_unchanged_total,
                files_pruned=files_pruned_total,
                elapsed_seconds=elapsed_seconds_total,
                skipped_unreadable_count=skipped_unreadable_count_total,
                skipped_unreadable_paths=tuple(skipped_unreadable_paths_sample),
                phase=state.scan_status.phase,
                current_drive=state.scan_status.current_drive,
                drives_total=drives_total,
                drives_done=state.scan_status.drives_done,
            )
        if not isinstance(exc, Exception):
            raise
        return

    _tidy_after_scan(state, watch)
    stopped = None if watch is None else watch.stop_reason()
    if cancelled or stopped is not None:
        with state.lock:
            state.scan_status = ScanStatus(
                status="cancelled",
                root=state.scan_status.root,
                started_at=started_at,
                finished_at=time.time(),
                error=None if stopped is None else scan_stopped_message(stopped),
                dirs_visited=dirs_visited_total,
                entries_total=entries_total_total,
                files_written=files_written_total,
                files_unchanged=files_unchanged_total,
                files_pruned=files_pruned_total,
                elapsed_seconds=elapsed_seconds_total,
                skipped_unreadable_count=skipped_unreadable_count_total,
                skipped_unreadable_paths=tuple(skipped_unreadable_paths_sample),
                phase=state.scan_status.phase,
                current_drive=None,
                drives_total=drives_total,
                drives_done=state.scan_status.drives_done,
            )
            # A cancelled run can still have written real records to the index (every batch
            # flushed before the stop point is durable -- see scanner.scan_tree's cancel_event
            # docstring), so any cached AI analysis must be treated as stale exactly like a
            # normal completion -- see ADR-0025.
            state.scan_generation += 1
        return

    with state.lock:
        state.scan_status = ScanStatus(
            status="completed",
            root=roots[0] if drives_total == 1 else None,
            started_at=started_at,
            finished_at=time.time(),
            dirs_visited=dirs_visited_total,
            entries_total=entries_total_total,
            files_written=files_written_total,
            files_unchanged=files_unchanged_total,
            files_pruned=files_pruned_total,
            elapsed_seconds=elapsed_seconds_total,
            skipped_unreadable_count=skipped_unreadable_count_total,
            skipped_unreadable_paths=tuple(skipped_unreadable_paths_sample),
            phase="done",
            entries_processed=entries_total_total,
            entries_estimated_total=entries_total_total,
            eta_seconds=0.0,
            current_drive=None,
            drives_total=drives_total,
            drives_done=drives_total,
        )
        # ADR-0025: a new completed scan invalidates any cached AI analysis -- callers compare
        # this against `AIAnalysisStatus.scan_generation` to detect a stale cache.
        state.scan_generation += 1

    # ADR-0040: warm the candidates cache in the background AFTER (never during) a full scan.
    auto_warm_after_scan(state, roots)


# --- Summary / category cards -------------------------------------------------------------


def _effective_reclaimable_bytes(candidate: Candidate) -> int:
    """The real byte count a user gets back if `candidate` is deleted -- hardlink-aware
    `reclaimable_bytes` (ADR-0006, populated today only for `exact_duplicate`) when set, else
    the naive logical `size_bytes` (every other category, where the two are equal in practice
    since only `duplicates` can share blocks with a surviving copy). Never sum `size_bytes`
    directly over a category that can contain hardlinked duplicates -- see
    docs/AUDIT-2026-08.md's P1 finding this fixes. Same pattern `list_duplicate_cluster_review`
    below already used correctly one tab over; every top-line byte total in this module that can
    include the `duplicates` category now goes through this one function instead of each
    re-deriving the same ternary."""
    if candidate.reclaimable_bytes is not None:
        return candidate.reclaimable_bytes
    return candidate.size_bytes


def _category_cards(candidates: Sequence[Candidate]) -> list[CategoryCardOut]:
    grouped: dict[tuple[str, Tier], list[Candidate]] = defaultdict(list)
    for candidate in candidates:
        grouped[(candidate.category_group, candidate.tier)].append(candidate)

    cards = []
    for (group, tier), items in grouped.items():
        total_bytes = sum(_effective_reclaimable_bytes(item) for item in items)
        cards.append(
            CategoryCardOut(
                category_group=group,
                category_label=category_label(group),
                tier=tier,
                file_count=len(items),
                total_bytes=total_bytes,
                total_bytes_human=format_bytes(total_bytes),
            )
        )
    cards.sort(key=lambda c: c.total_bytes, reverse=True)
    return cards


def _index_stat_signature(db_path: Path) -> tuple[int, int, int]:
    """(db mtime_ns, db size, wal size); a missing file reads as zeros. The index runs in WAL
    mode, so an uncheckpointed commit grows the `-wal` file while the main file's stat stays
    put (and a checkpoint/close later changes the main file). The WAL's MTIME is deliberately
    excluded: merely opening and closing a connection rewrites it (measured: it changed on every
    `ScanIndex` open with no data change), which would defeat the cache on every request."""

    def stat_of(path: Path) -> tuple[int, int]:
        try:
            st = path.stat()
        except OSError:
            return 0, 0
        return st.st_mtime_ns, st.st_size

    db_mtime_ns, db_size = stat_of(db_path)
    return db_mtime_ns, db_size, stat_of(Path(str(db_path) + "-wal"))[1]


def cached_physical_size_bytes(
    index: ScanIndex, state: AppState, *, under: Path | None = None
) -> int:
    """`physical_size_bytes(index.full_inventory(under))` computed in SQL and memoized.

    Keyed on `state.scan_generation` (a completed/cancelled scan bumped it) PLUS the index
    files' stat signature, because the index can also change without this process's generation
    moving (another process's scan or `reclaim prune-index`); a changed signature just
    recomputes. Held under `physical_size_cache_lock` so concurrent callers single-flight.
    """
    scope = None if under is None else str(under)
    with state.physical_size_cache_lock:
        key: tuple[object, ...] = (
            state.scan_generation,
            *_index_stat_signature(state.db_path),
        )
        cached = state.physical_size_cache.get(scope)
        if cached is not None and cached[0] == key:
            return cached[1]
        total = index.physical_size_bytes_total(under)
        state.physical_size_cache[scope] = (key, total)
        return total


def _reconciliation_fields(
    index: ScanIndex, state: AppState
) -> tuple[str | None, int | None, float | None]:
    """`(volume, delta_bytes, delta_pct)` for `SummaryResponse`'s volume-level reconciliation
    (P0-5), against the first drive root (in sorted order, so `C:` before `D:`) that a scan has
    ever walked in full, as recorded in the index (`ScanIndex.completed_scan_roots`, D1) -- so it
    survives a restart and covers each drive of a multi-drive scan. `(None, None, None)` while a
    scan is running (the index is mid-update) or when no drive root was ever walked in full:
    `compute_disk_reconciliation` has no way to distinguish a real inaccessible-directory
    undercount from "this index just never covered the whole volume", and this function never
    guesses. `OSError` (a real `shutil.disk_usage` failure -- e.g. the volume was unmounted since
    the scan) skips that root rather than surfacing a 500 on an otherwise-working endpoint.
    """
    with state.lock:
        if state.scan_status.status == "running":
            return None, None, None
    for root in index.completed_scan_roots():
        if not is_volume_root(root):
            continue
        try:
            report = compute_disk_reconciliation(
                index, root, indexed_bytes=cached_physical_size_bytes(index, state, under=root)
            )
        except (NotAVolumeRootError, OSError) as exc:
            logger.warning("api.reconciliation_unavailable", volume=str(root), error=str(exc))
            continue
        return report.volume, report.delta_bytes, report.delta_pct
    return None, None, None


def build_summary(state: AppState, *, require_warm: bool = True) -> SummaryResponse:
    """`require_warm` (default True): raise `CandidatesNotWarmError` on a cold/stale cache
    instead of computing it in-line -- see `require_warm_candidates`."""
    # D12: the most recent COMPLETED scan's skipped/unreadable accounting -- in-memory,
    # process-session state like `scan_status` itself (read under `state.lock`, same pattern
    # `build_treemap` uses for `scan_status.root`), never persisted to the index (it isn't a
    # `FileRecord`, there's nothing on disk to store).
    with state.lock:
        skipped_unreadable_count = state.scan_status.skipped_unreadable_count or 0
        skipped_unreadable_paths = list(state.scan_status.skipped_unreadable_paths or ())

    with ScanIndex(state.db_path) as index:
        # P0-5: persisted (index-wide, survives an app restart) accounting -- unlike
        # `skipped_unreadable_*` above, computed even when `has_any_records()` is False (a scan
        # whose very root was itself unreadable can produce an inaccessible-path row with zero
        # real `files` rows to show for it).
        inaccessible = index.inaccessible_summary()
        excluded_count, excluded_unmeasured, excluded_measured_at = index.excluded_summary()
        reconciliation_volume, reconciliation_delta_bytes, reconciliation_delta_pct = (
            _reconciliation_fields(index, state)
        )

        if not index.has_any_records():
            return SummaryResponse(
                has_scan=False,
                total_indexed_bytes=0,
                total_indexed_human=format_bytes(0),
                tier_a_bytes=0,
                tier_a_count=0,
                tier_b_bytes=0,
                tier_b_count=0,
                categories=[],
                skipped_unreadable_count=skipped_unreadable_count,
                skipped_unreadable_paths=skipped_unreadable_paths,
                inaccessible_path_count=inaccessible.path_count,
                inaccessible_known_bytes=inaccessible.known_bytes,
                inaccessible_unknown_count=inaccessible.unknown_count,
                reconciliation_volume=reconciliation_volume,
                reconciliation_delta_bytes=reconciliation_delta_bytes,
                reconciliation_delta_pct=reconciliation_delta_pct,
                excluded_folder_count=excluded_count,
                excluded_unmeasured_count=excluded_unmeasured,
                excluded_measured_at=excluded_measured_at,
            )
        if require_warm:
            require_warm_candidates(state)
        total_indexed_bytes = cached_physical_size_bytes(index, state)
        candidates = _cached_all_candidates(index, state)

    tier_a = [c for c in candidates if c.tier == Tier.A]
    tier_b = [c for c in candidates if c.tier == Tier.B]
    return SummaryResponse(
        has_scan=True,
        total_indexed_bytes=total_indexed_bytes,
        total_indexed_human=format_bytes(total_indexed_bytes),
        tier_a_bytes=sum(_effective_reclaimable_bytes(c) for c in tier_a),
        tier_a_count=len(tier_a),
        tier_b_bytes=sum(_effective_reclaimable_bytes(c) for c in tier_b),
        tier_b_count=len(tier_b),
        categories=_category_cards(candidates),
        skipped_unreadable_count=skipped_unreadable_count,
        skipped_unreadable_paths=skipped_unreadable_paths,
        inaccessible_path_count=inaccessible.path_count,
        inaccessible_known_bytes=inaccessible.known_bytes,
        inaccessible_unknown_count=inaccessible.unknown_count,
        reconciliation_volume=reconciliation_volume,
        reconciliation_delta_bytes=reconciliation_delta_bytes,
        reconciliation_delta_pct=reconciliation_delta_pct,
        excluded_folder_count=excluded_count,
        excluded_unmeasured_count=excluded_unmeasured,
        excluded_measured_at=excluded_measured_at,
    )


# --- Treemap -------------------------------------------------------------------------------

# P0-5 treemap follow-up: the synthetic category_group `_inaccessible_treemap_node` emits --
# see `schemas.category_label`'s "inaccessible" entry and `TreemapNodeOut.is_inaccessible`'s
# docstring for why this can never collide with a real detector's category_group.
_INACCESSIBLE_CATEGORY_GROUP = "inaccessible"


def _inaccessible_explanation(summary: InaccessibleSummary) -> str:
    """One-line, human-readable reason string for the synthetic inaccessible-bucket treemap
    node -- rendered by `treemap.js`'s tooltip so the WHY is visible in the treemap itself, not
    only in the separate `/api/summary` banner (`app.js::renderInaccessibleNote`). Mirrors that
    function's own wording (same "best-effort estimate, not a claim of completeness" framing)
    rather than inventing a second copy voice for the same underlying fact."""
    text = (
        f"{summary.path_count} path(s) could not be read due to permissions or a real I/O "
        "error -- size shown is a best-effort estimate, not an exact figure."
    )
    if summary.unknown_count:
        text += (
            f" {summary.unknown_count} of those have no size estimate at all, so the true "
            "total is larger than the bytes shown here."
        )
    return text


def _inaccessible_treemap_node(summary: InaccessibleSummary) -> TreemapNodeOut:
    """The single synthetic node representing `ScanIndex.inaccessible_summary`'s bucket inside
    the treemap itself (P0-5 follow-up) -- `is_candidate=False`/`is_inaccessible=True` mark it
    as informational-only so nothing that later grows a "click a node to select it" flow can
    ever mistake this for a real, actionable path: the underlying paths are, by definition,
    ones Reclaim could not read, so there is nothing real behind this node to select or delete.
    `path` is a synthetic marker (never a real filesystem path) for the same reason."""
    return TreemapNodeOut(
        path="__inaccessible__",
        label="Inaccessible / unreadable",
        size_bytes=summary.known_bytes,
        size_human=format_bytes(summary.known_bytes),
        category_group=_INACCESSIBLE_CATEGORY_GROUP,
        category_label=category_label(_INACCESSIBLE_CATEGORY_GROUP),
        is_dir=False,
        is_candidate=False,
        is_inaccessible=True,
        explanation=_inaccessible_explanation(summary),
    )


def build_treemap(
    state: AppState, *, max_nodes: int = 60, require_warm: bool = True
) -> TreemapResponse:
    with ScanIndex(state.db_path) as index:
        if not index.has_any_records():
            return TreemapResponse(
                has_scan=False,
                root=None,
                total_bytes=0,
                total_bytes_human=format_bytes(0),
                nodes=[],
            )

        with state.lock:
            root = state.scan_status.root

        if root is None:
            # Persisted data exists (from a prior process's scan) but this process's in-memory
            # session never recorded a root (fresh restart) — nothing safe to enumerate one
            # level under without guessing, so report real data presence with an empty node
            # list rather than fabricating a root. See AppState's docstring on the in-memory
            # session-state simplification this follows from.
            return TreemapResponse(
                has_scan=True, root=None, total_bytes=0, total_bytes_human=format_bytes(0), nodes=[]
            )

        children = index.direct_children(root)
        if require_warm:
            require_warm_candidates(state)
        candidates = _cached_all_candidates(index, state)
        candidate_by_path = {c.path: c for c in candidates}

        nodes: list[TreemapNodeOut] = []
        for child in children:
            size = index.subtree_size_bytes(child.path) if child.is_dir else child.size_bytes
            if size <= 0:
                continue
            candidate = candidate_by_path.get(child.path)
            group = candidate.category_group if candidate is not None else "other"
            nodes.append(
                TreemapNodeOut(
                    path=child.path.as_posix(),
                    label=child.path.name,
                    size_bytes=size,
                    size_human=format_bytes(size),
                    category_group=group,
                    category_label=category_label(group),
                    is_dir=child.is_dir,
                    is_candidate=candidate is not None,
                )
            )
        nodes.sort(key=lambda n: n.size_bytes, reverse=True)
        nodes = nodes[:max_nodes]

        # P0-5 treemap follow-up: the inaccessible bucket is a real, always-visible node in the
        # treemap itself (not just the `/api/summary` banner), scoped to THIS root the same way
        # `total_bytes` below is -- appended after the size-based `max_nodes` truncation above so
        # it's never silently dropped for being small relative to the biggest real directories,
        # and never counts against that cap.
        inaccessible = index.inaccessible_summary(under=root)
        if inaccessible.path_count > 0:
            nodes.append(_inaccessible_treemap_node(inaccessible))

        total_bytes = index.subtree_size_bytes(root)

    return TreemapResponse(
        has_scan=True,
        root=root.as_posix(),
        total_bytes=total_bytes,
        total_bytes_human=format_bytes(total_bytes),
        nodes=nodes,
    )


# --- Candidates / duplicate clusters --------------------------------------------------------


def _duplicate_member_out(record: FileRecord, *, is_keep: bool) -> DuplicateMemberOut:
    return DuplicateMemberOut(
        path=record.path.as_posix(),
        size_bytes=record.size_bytes,
        size_human=format_bytes(record.size_bytes),
        ctime=record.ctime,
        ctime_iso=datetime.fromtimestamp(record.ctime, tz=UTC).isoformat(),
        is_keep=is_keep,
    )


def _duplicate_cluster_out(cluster: DuplicateCluster) -> DuplicateClusterOut:
    return DuplicateClusterOut(
        full_hash=cluster.full_hash,
        members=[
            _duplicate_member_out(member, is_keep=member.path == cluster.keep.path)
            for member in cluster.members
        ],
    )


def _index_clusters_by_duplicate_path(
    clusters: Sequence[DuplicateCluster],
) -> dict[Path, DuplicateCluster]:
    """Maps every non-keep cluster member's path to its cluster — the shape `Candidate` records
    (one per non-keep duplicate) need to look up their side-by-side comparison data."""
    by_path: dict[Path, DuplicateCluster] = {}
    for cluster in clusters:
        for duplicate in cluster.duplicates:
            by_path[duplicate.path] = cluster
    return by_path


def _candidate_out(candidate: Candidate, cluster: DuplicateCluster | None) -> CandidateOut:
    return CandidateOut(
        path=candidate.path.as_posix(),
        is_dir=candidate.is_dir,
        category=candidate.category,
        category_group=candidate.category_group,
        category_label=category_label(candidate.category_group),
        size_bytes=candidate.size_bytes,
        size_human=format_bytes(candidate.size_bytes),
        tier=candidate.tier,
        rationale=candidate.rationale,
        rebuild_instruction=candidate.rebuild_instruction,
        recovery_cost_note=candidate.recovery_cost_note,
        reclaimable_bytes=candidate.reclaimable_bytes,
        safety_verdict=candidate.safety_verdict,
        safety_reason_code=candidate.safety_reason_code,
        duplicate_cluster=_duplicate_cluster_out(cluster) if cluster is not None else None,
    )


def list_candidates(
    state: AppState, *, tier: str, category_group: str | None, require_warm: bool = True
) -> CandidatesResponse:
    with ScanIndex(state.db_path) as index:
        if not index.has_any_records():
            return CandidatesResponse(
                has_scan=False,
                candidates=[],
                count=0,
                total_bytes=0,
                total_bytes_human=format_bytes(0),
            )

        if require_warm:
            require_warm_candidates(state)
        candidates = _cached_all_candidates(index, state)
        needs_cluster_info = category_group in (None, "duplicates") and any(
            c.category_group == "duplicates" for c in candidates
        )
        cluster_by_path = (
            _index_clusters_by_duplicate_path(
                find_duplicate_clusters(
                    index,
                    min_reclaim_bytes=state.config.categories.duplicates.min_reclaim_bytes,
                    exclusion_patterns=state.safety.exclusion_patterns,
                    checkpoint=stop_duplicate_check(exclusions.watch_for_computing(state)),
                )
            )
            if needs_cluster_info
            else {}
        )

    tiers = _TIER_SELECTIONS[tier]
    filtered = [c for c in candidates if c.tier in tiers]
    if category_group is not None:
        filtered = [c for c in filtered if c.category_group == category_group]

    out = [_candidate_out(c, cluster_by_path.get(c.path)) for c in filtered]
    total_bytes = sum(_effective_reclaimable_bytes(c) for c in filtered)
    return CandidatesResponse(
        has_scan=True,
        candidates=out,
        count=len(out),
        total_bytes=total_bytes,
        total_bytes_human=format_bytes(total_bytes),
    )


# One-click clean is scoped to categorically-safe groups ONLY — safe by the rebuild-command
# definition ADR-0005's `REBUILDABLE_CATEGORY_GROUPS` already establishes for three of these
# four, plus `crash_dumps` (never useful once the crash they document is resolved). Deliberately
# excludes `duplicates` (keeps exactly one copy by design — which copy needs eyeballing, not a
# one-click default), `model_caches` (large, sometimes gated/unrecoverable), `old_installers`/
# `archive_pairs`/`large_logs` (all still go through per-item review), and every AI suggestion
# (recommend-only by construction; see evals/test_ai_safety_gate.py) — those all stay in the
# existing Review Queue's per-item confirmation flow, never auto-selected here.
_ONE_CLICK_SAFE_CATEGORY_GROUPS: frozenset[str] = frozenset(
    {"package_caches", "temp_and_browser_caches", "crash_dumps", "dev_artifacts"}
)


def build_one_click_summary(
    state: AppState, *, require_warm: bool = True
) -> OneClickCleanSummaryResponse:
    """Groups the current scan's `_ONE_CLICK_SAFE_CATEGORY_GROUPS` candidates for the
    dashboard's one-click clean button, in plain language (`plain_language_category`) with the
    real measured size/count per group.

    This is the SINGLE place that resolves "which categorically-safe items exist right now" to
    an explicit path list — the dashboard's one-click apply flattens `OneClickGroupOut.paths`
    across the selected groups and sends that list straight through to the existing
    `POST /api/apply`'s `paths` field (with `tier="both"`, since safe mode forces every
    candidate's tier to B — see ADR-0023 guarantee 3 — and the review-queue apply flow already
    defaults tier to "A"). This is a UI/API presentation grouping only: it never bypasses
    `apply_selection`'s safe-mode guard (a blanket tier/category-group selection with no
    explicit `paths` is still refused regardless of what this function returns), and every
    category/tier/method decision continues to run through the exact same `apply_batch` call
    every other apply path uses.
    """
    with ScanIndex(state.db_path) as index:
        if not index.has_any_records():
            return OneClickCleanSummaryResponse(
                has_scan=False,
                groups=[],
                total_bytes=0,
                total_bytes_human=format_bytes(0),
                total_file_count=0,
            )
        if require_warm:
            require_warm_candidates(state)
        candidates = _cached_all_candidates(index, state)

    grouped: dict[str, list[Candidate]] = defaultdict(list)
    for candidate in candidates:
        if candidate.category_group in _ONE_CLICK_SAFE_CATEGORY_GROUPS:
            grouped[candidate.category_group].append(candidate)

    groups: list[OneClickGroupOut] = []
    for group, items in grouped.items():
        plain_label, safety_reason = plain_language_category(group)
        total_bytes = sum(_effective_reclaimable_bytes(item) for item in items)
        groups.append(
            OneClickGroupOut(
                category_group=group,
                plain_label=plain_label,
                safety_reason=safety_reason,
                file_count=len(items),
                total_bytes=total_bytes,
                total_bytes_human=format_bytes(total_bytes),
                paths=[item.path.as_posix() for item in items],
            )
        )
    groups.sort(key=lambda g: g.total_bytes, reverse=True)

    total_bytes = sum(g.total_bytes for g in groups)
    total_file_count = sum(g.file_count for g in groups)
    return OneClickCleanSummaryResponse(
        has_scan=True,
        groups=groups,
        total_bytes=total_bytes,
        total_bytes_human=format_bytes(total_bytes),
        total_file_count=total_file_count,
    )


_DUPLICATE_CLUSTER_REVIEW_LIMIT = 15


def _read_warm_candidates_and_clusters(
    state: AppState,
) -> tuple[list[Candidate], list[DuplicateCluster]]:
    """The cached candidates and the clusters they were generated from, read together under
    `candidates_cache_lock` so they always belong to the same compute. NON-blocking acquire (see
    `is_candidates_cache_warm`): a warm-up in flight holds that lock for its whole duration, and
    a request thread must 409 rather than wait. Raises `CandidatesNotWarmError` unless warm."""
    if state.candidates_cache_lock.acquire(blocking=False):
        try:
            if (
                state.candidates_cache is not None
                and state.candidates_clusters_cache is not None
                and state.candidates_cache_key == _candidates_cache_key(state)
            ):
                return state.candidates_cache, state.candidates_clusters_cache
        finally:
            state.candidates_cache_lock.release()
    require_warm_candidates(state)
    # Warm by the check above but the cache moved between it and the read (a new compute or an
    # invalidation landed): report not-warm rather than block or recompute.
    raise CandidatesNotWarmError(
        "the candidates cache changed while it was being read -- retry",
        stale_reason="computing",
    )


def list_duplicate_cluster_review(
    state: AppState, *, limit: int = _DUPLICATE_CLUSTER_REVIEW_LIMIT
) -> DuplicateClusterReviewResponse:
    """ADR-0007: the `limit` largest exact-duplicate clusters by hardlink-aware reclaimable
    bytes, keep-vs-delete paths shown side by side — so a human eyeballs the survivor before any
    apply, not just the biggest logical-size candidates. Reuses `generate_duplicate_candidates`'s
    own safety filtering (whole-cluster exclusion on a BLOCKED non-kept member; ADR-0008's
    per-member model-cache/cross-environment exclusion) rather than recomputing it, so this view
    can never show a cluster the apply pipeline itself would refuse to touch — and the member
    list actually DISPLAYED is restricted to the kept copy plus only the members that survived
    that filtering, never a member ADR-0008 excluded (a raw, unfiltered `cluster` would otherwise
    show an excluded path as if it were still proposed for deletion, which it isn't).

    Reads the clusters AND candidates the warm-up computed together (`state.candidates_cache`/
    `candidates_clusters_cache`, one `find_duplicate_clusters` pass) and never hashes anything
    itself: a cold or stale cache raises `CandidatesNotWarmError` (typed 409 + courtesy warm-up in
    the route), exactly like every other reader. This endpoint used to run its own uncached
    whole-index dedup pass per request, which competed with the warm-up for the same index
    (ADR-0037 addendum). Candidates come from the scope-filtered cache (AE1), so a cluster whose
    non-kept members all fall outside the allowed apply roots is not shown, consistently with
    every other view."""
    with ScanIndex(state.db_path) as index:
        if not index.has_any_records():
            return DuplicateClusterReviewResponse(has_scan=False, clusters=[])

    cached_candidates, clusters = _read_warm_candidates_and_clusters(state)
    candidate_by_path = {c.path: c for c in cached_candidates if c.category_group == "duplicates"}

    rows: list[DuplicateClusterReviewOut] = []
    for cluster in clusters:
        surviving_duplicates = tuple(d for d in cluster.duplicates if d.path in candidate_by_path)
        if not surviving_duplicates:
            # Every non-kept member is missing from the candidate list — either the whole
            # cluster was excluded (a member is SafetyValidator-BLOCKED), every member was
            # excluded per-path (ADR-0008: model-cache/cross-environment), or it fell below the
            # materiality floor. Either way there's nothing here to review.
            continue
        member_candidates = [candidate_by_path[d.path] for d in surviving_duplicates]
        display_cluster = _dataclass_replace(cluster, duplicates=surviving_duplicates)
        reclaimable_total = sum(_effective_reclaimable_bytes(c) for c in member_candidates)
        rows.append(
            DuplicateClusterReviewOut(
                cluster=_duplicate_cluster_out(display_cluster),
                reclaimable_bytes=reclaimable_total,
                reclaimable_bytes_human=format_bytes(reclaimable_total),
                needs_review=cluster_needs_manual_review(display_cluster),
                rationale=member_candidates[0].rationale,
            )
        )

    rows.sort(key=lambda row: row.reclaimable_bytes, reverse=True)
    return DuplicateClusterReviewResponse(has_scan=True, clusters=rows[:limit])


# --- Apply / dry-run -------------------------------------------------------------------------

# ADR-0025: the retention window given to a `_build_user_selected_candidate` result when applied
# in power mode with method="vault" -- irrelevant in safe mode, which forces recycle_bin
# unconditionally regardless of any candidate's retention_days (see `apply_batch`'s own
# docstring). 30 days matches this project's other reviewed-by-a-human category defaults
# (e.g. dev_artifacts' test fixture retention in tests/test_api.py) rather than inventing a new
# number.
_USER_SELECTED_RETENTION_DAYS = 30


def _build_user_selected_candidate(
    path_str: str,
    *,
    safety: SafetyValidator,
    git_cache: GitRepoCache,
    home: Path,
    scan_index: ScanIndex,
) -> Candidate | None:
    """ADR-0025 decision 6: builds a fresh, independently `SafetyValidator`-evaluated `Candidate`
    for a path the caller explicitly named that ISN'T already part of the deterministic
    candidate set -- the common case for an AI-suggestion apply (an ordinary photo/document no
    rule detector ever flags). Returns `None` (silently excluded, never an error) for a path
    that no longer exists, is a directory, or fails a FRESH safety evaluation -- the same
    "BLOCKED means excluded, not erroring the whole request" posture
    `reclaim.ai.safety.filter_paths_through_safety_validator` and `detectors.generate_candidates`
    already use. Always `Tier.B` (never A -- this path was never auto-quarantine-eligible) and
    a real, disclosed `retention_days` so a power-mode vault apply gets a genuine restore
    window.

    AN5 (2026-08-23 audit): a path outside `home` is excluded here (same silent-exclusion
    posture as the checks above) unless it's already present in `scan_index` -- live-reproduced
    finding: `resolve_allowed_apply_roots`' root-containment check alone treats ANY path under a
    confirmed-but-broad scan root as authorized, including a file created after that scan ran
    and never actually surfaced as a candidate. This is the breadth-bound half of the fix;
    `resolve_allowed_apply_roots`' own TTL is the time-bound half. A within-home path needs
    neither check -- unchanged, matches every other apply path in this codebase."""
    path = Path(path_str)
    record = build_record_for_path(path, git_cache)
    if record is None or record.is_dir:
        return None
    if not check_within_allowed_scope(path, allowed_roots=[home]) and not scan_index.record_exists(
        path
    ):
        return None
    result = safety.evaluate(record)
    if result.verdict != Verdict.ELIGIBLE:
        return None
    # ADR-0036: the identity/size/mtime baseline is the SCAN's record of this path when there is
    # one, not the fresh stat just taken above -- a file modified after the scan used to drop out
    # of the rule-based candidates (the ADR-0035 decision-point re-stat) and re-enter here with a
    # fresh baseline that trivially matches itself, defeating `apply_batch`'s preflight. Only a
    # path the scan never saw (outside the index) falls back to the fresh record.
    baseline = scan_index.get_record(path) or record
    return Candidate(
        path=path,
        is_dir=False,
        category="user_selected_file",
        category_group="user_selected",
        size_bytes=baseline.size_bytes,
        tier=Tier.B,
        rationale=(
            "Individually selected (e.g. from the AI Suggestions view) -- safety-validated "
            "independently, the same SafetyValidator pass every deterministic candidate goes "
            "through, immediately before this apply."
        ),
        rebuild_instruction=None,
        safety_verdict=result.verdict,
        safety_reason_code=result.reason_code,
        retention_days=_USER_SELECTED_RETENTION_DAYS,
        # P0-K1a: `baseline` above is the scan-index row when the scan saw this path, else the
        # FRESH `FileRecord` (just built by `build_record_for_path` a few lines up) -- its
        # dev/ino/mtime are the scan-time baseline for `executor._preflight_skip_reason`'s
        # identity re-check, same as the other two `Candidate`-construction sites. This is the
        # third and only other place a `Candidate` reaching `apply_batch` is built from real
        # data -- leaving it at the 0/0/0.0 default would silently disable the identity check
        # for every AI-suggestion/user-selected apply, not just narrow its coverage.
        dev=baseline.dev,
        ino=baseline.ino,
        mtime=baseline.mtime,
    )


def _apply_response(report: BatchApplyReport) -> ApplyResponse:
    items = [
        ItemApplyResultOut(
            path=item.path.as_posix(),
            category=item.category,
            category_group=item.category_group,
            size_bytes=item.size_bytes,
            tier=item.tier,
            method=item.method,
            succeeded=item.succeeded,
            error=item.error,
            vault_path=item.vault_path.as_posix() if item.vault_path is not None else None,
            skip_reason=item.skip_reason,
            synchronously_purged=item.synchronously_purged,
            postcondition_verification_failed=item.postcondition_verification_failed,
            vault_copy_note=item.vault_copy_note,
        )
        for item in report.items
    ]
    breakdown = [
        CategoryBreakdownOut(
            category_group=group,
            category_label=category_label(group),
            count=data.count,
            bytes_freed=data.bytes_freed,
            bytes_freed_human=format_bytes(data.bytes_freed),
            bytes_moved=data.bytes_moved,
            bytes_moved_human=format_bytes(data.bytes_moved),
        )
        for group, data in sorted(report.category_breakdown.items())
    ]
    return ApplyResponse(
        batch_id=report.batch_id,
        apply=report.apply,
        method=report.method,
        items=items,
        files_processed=report.files_processed,
        files_succeeded=report.files_succeeded,
        files_failed=report.files_failed,
        bytes_freed=report.bytes_freed,
        bytes_freed_human=format_bytes(report.bytes_freed),
        category_breakdown=breakdown,
        disk_free_before_bytes=report.disk_free_before_bytes,
        disk_free_after_bytes=report.disk_free_after_bytes,
        disk_free_delta_bytes=report.disk_free_delta_bytes,
        synchronously_purged_count=report.synchronously_purged_count,
        bytes_synchronously_purged=report.bytes_synchronously_purged,
        bytes_moved=report.bytes_moved,
        bytes_moved_human=format_bytes(report.bytes_moved),
    )


def resolve_apply_selection(
    state: AppState, request: ApplyRequest
) -> tuple[list[Candidate], QuarantineMethod, bool]:
    """Synchronous, request-shape validation + candidate selection for `POST /api/apply`
    (fix/apply-progress-feedback) -- split out of what used to be `apply_selection`'s single
    synchronous call so a malformed/refused REQUEST (safe mode's blanket-selection gate) still
    fails fast with an immediate HTTP error exactly as before that endpoint became a
    background-task + polling pattern (see `run_apply`) -- only the real, potentially slow
    `apply_batch` filesystem work moved to the background.

    Returns `(selected, method, apply)` -- `apply` is `not request.dry_run`, resolved here so
    `run_apply` never needs to see the request/dry_run inversion again (see `ApplyRequest.
    dry_run`'s docstring for why `dry_run=True` -> `apply=False` is not an inversion bug).
    """
    live_mode = state.live_mode

    # Stage 2 "no batch-auto for ANY category" gate: a blanket tier/category-group selection
    # with no explicit per-item `paths` is exactly the one-click "apply everything this tier
    # matches" flow safe mode must never allow — every safe-mode apply must be an explicitly
    # enumerated, human-picked list of paths. (Tier is already forced to B for every candidate
    # in safe mode — see detectors.generate_candidates — so this is a second, independent gate,
    # not the only thing standing between a request and a blanket apply.)
    if live_mode == Mode.SAFE and request.paths is None:
        raise SafeModeViolationError(
            "safe mode requires an explicit paths list for /api/apply — a blanket tier/"
            "category-group selection with no per-item paths is refused, even as a dry run "
            "would be misleading about what a real apply is allowed to do. Select specific "
            "items to apply."
        )

    # perf/apply-scoped-to-paths: an explicit `request.paths` list means we only need to
    # know about THOSE files, not every duplicate cluster in the whole index. Computing
    # the full `_all_candidates` unconditionally here used to call
    # `generate_duplicate_candidates` -> `find_duplicate_clusters`, which BLAKE3-hashes
    # every size-duplicate candidate across the ENTIRE persisted index -- real, unavoidable
    # disk I/O and CPU that scales with total rows scanned, ever, not with this request.
    # Measured on a 3.15M-row index (a machine that had scanned its whole drive over time):
    # a dry-run preview of ONE explicitly-selected AI-suggested file held `state.lock` for
    # 6+ minutes of continuous multi-core work before this fix -- indistinguishable from a
    # hang from the caller's side. `generate_candidates` (rule-based detectors: dev
    # artifacts, temp files, etc.) stays in the scoped path below -- it's cheap per-row
    # metadata matching, no hashing, and a requested path that a rule already flagged still
    # needs its real category/tier, not a generic "user_selected_file" fallback label.
    # Only a genuinely blanket apply (`request.paths is None` -- power mode only; safe mode
    # already refuses this above) still needs the full duplicate-cluster universe, since
    # there's no explicit path list to build fallback candidates from. Goes through
    # `_cached_all_candidates` (perf/dedup-cache, docs/AUDIT-2026-08.md P0-3) rather than
    # `_all_candidates` directly -- this was one of the 5 uncached call sites that fix covers.
    if request.paths is None:
        if not is_candidates_cache_warm(state):
            raise CandidatesNotWarmError(
                "the candidates cache is not warm yet -- call POST /api/candidates/warm and "
                "poll GET /api/candidates/warm-status until status is 'ready', then retry this "
                "apply request",
                stale_reason=candidates_cache_stale_reason(state) or "computing",
            )
        with ScanIndex(state.db_path) as index:
            candidates = _cached_all_candidates(index, state)
    elif is_candidates_cache_warm(state):
        # perf/path-scoped-apply-cache: a warm cache (same key as every read path -- see
        # `_candidates_cache_key`) replaces ONLY the detection recompute that cost minutes on a
        # large index. Nothing downstream is skipped: every apply-time check (identity re-verify,
        # scope/ownership, hardlink, preflight, postcondition) still runs inside `apply_batch`
        # on whatever this returns, exactly as for a freshly detected candidate, and a cached
        # entry whose file changed since the scan is refused there. Duplicate-cluster candidates
        # are excluded so a duplicate requested by path keeps resolving through
        # `_build_user_selected_candidate` below, as it did before this cache was used here.
        with ScanIndex(state.db_path) as index:
            candidates = [
                c for c in _cached_all_candidates(index, state) if c.category_group != "duplicates"
            ]
    else:
        with ScanIndex(state.db_path) as index:
            candidates = generate_candidates(index, state.effective_config, state.safety)

    tiers = _TIER_SELECTIONS[request.tier]
    selected = [c for c in candidates if c.tier in tiers]
    if request.category_group is not None:
        selected = [c for c in selected if c.category_group == request.category_group]
    if request.paths is not None:
        wanted = {Path(p).as_posix() for p in request.paths}
        selected = [c for c in selected if c.path.as_posix() in wanted]

        # ADR-0025 decision 6: a requested path NOT already a deterministic candidate (the
        # common case for an AI-suggestion apply, and now also every exact-duplicate applied
        # by explicit path -- see the perf note above) still gets a real, independent safety
        # pass here and, if eligible, joins the batch at Tier B -- "acting on an AI suggestion
        # flows through the exact same apply path as if hand-picked," not silently dropped
        # just because no rule detector happened to flag it. Trade-off, disclosed rather than
        # hidden: an exact-duplicate file applied this way now reports
        # category="user_selected_file" instead of "duplicates" in the batch breakdown --
        # cosmetic (the safety evaluation, quarantine method, and restore path are all
        # identical either way), traded deliberately for not hashing the whole index on
        # every apply request.
        already_matched = {c.path.as_posix() for c in selected}
        unmatched_paths = wanted - already_matched
        if unmatched_paths:
            git_cache = GitRepoCache(state.safety.exclusion_patterns)
            # AN5: a fresh `ScanIndex` handle for the outside-home membership check below --
            # the one opened above (for `generate_candidates`) has already closed by this point,
            # and reopening only here (not unconditionally) keeps the common, all-matched case
            # free of the extra open/close, same P0-3 perf discipline the block above already
            # follows.
            with ScanIndex(state.db_path) as membership_index:
                for path_str in unmatched_paths:
                    user_selected = _build_user_selected_candidate(
                        path_str,
                        safety=state.safety,
                        git_cache=git_cache,
                        home=Path.home(),
                        scan_index=membership_index,
                    )
                    if user_selected is not None:
                        selected.append(user_selected)

    # Safe mode only ever allows recycle_bin (apply_batch enforces this structurally
    # regardless of what's resolved here) — auto-resolved so the dashboard doesn't need its
    # own method selector disabled/hidden depending on mode to avoid a confusing 400.
    method: QuarantineMethod = "recycle_bin" if live_mode == Mode.SAFE else request.method
    return selected, method, not request.dry_run


def to_apply_status_out(status: ApplyStatus) -> ApplyStatusOut:
    """Pure formatter -- mirrors `to_scan_status_out`'s role for `ScanStatus`."""
    return ApplyStatusOut(
        status=status.status,
        items_processed=status.items_processed,
        items_total=status.items_total,
        current_category=status.current_category,
        started_at=status.started_at,
        finished_at=status.finished_at,
        error=status.error,
        result=_apply_response(status.result) if status.result is not None else None,
    )


def run_apply(
    state: AppState,
    selected: list[Candidate],
    method: QuarantineMethod,
    apply: bool,
    started_at: float,
    watch: ExclusionWatch | None = None,
) -> None:
    """Background-task body for `POST /api/apply` (fix/apply-progress-feedback) -- same
    threading/locking posture as `run_scan`: runs on Starlette's worker-thread pool, never blocks
    the event loop; `state.lock` guards every read/write of `apply_status` against a concurrent
    `GET /api/apply/status` poll.

    `on_progress` updates `state.apply_status` at the same interval-gated cadence `executor.
    apply_batch`'s own heartbeat log uses (ADR-0026), so polling sees real incremental progress
    during a long-running vault apply, not just idle/running/completed. A failure here --
    including `SafetyInvariantError` (defense-in-depth; should never trigger since `apply_batch`'s
    BLOCKED-candidate check should never find anything, every candidate already having passed
    `SafetyValidator` upstream) -- is recorded on `apply_status` (surfaced via the status
    endpoint), never raised into the background-task machinery where it would just be logged and
    lost -- identical posture to `run_scan`/`run_ai_analysis`.
    """

    def _on_progress(items_processed: int, items_total: int, current_category: str) -> None:
        with state.lock:
            state.apply_status.items_processed = items_processed
            state.apply_status.items_total = items_total
            state.apply_status.current_category = current_category

    # ADR-0059: the caller takes the watch before it chooses `selected`
    watch = watch or exclusions.watch_for_run(state)
    try:
        # P0-K1a/M1: a fresh `ScanIndex` opened right here so `apply_batch`'s full-subtree
        # re-walk has the SAME persisted scan data to re-verify irreversible directory
        # candidates against -- `selected` above was built from its own separately-scoped
        # `with ScanIndex(...)` block that has already closed by this point.
        with ScanIndex(state.db_path) as apply_scan_index:
            report = apply_batch(
                selected,
                safety=state.safety,
                apply=apply,
                method=method,
                mode=state.live_mode,
                vault_dir=state.vault_dir,
                manifest_path=state.manifest_path,
                direct_delete_size_guard_bytes=state.config.safety.direct_delete_size_guard_bytes,
                direct_delete_size_guard_retention_days=(
                    state.config.safety.direct_delete_size_guard_retention_days
                ),
                direct_delete_entry_count_guard=(
                    state.config.safety.direct_delete_entry_count_guard
                ),
                allowed_roots=resolve_allowed_apply_roots(state),
                on_progress=_on_progress,
                scan_index=apply_scan_index,
                exclusion_watch=watch,
            )
    except BaseException as exc:  # broad on purpose: a background-task exception must surface via
        # the status endpoint, never crash silently into Starlette's background-task machinery.
        # BaseException, re-raised below when it is not an Exception: see `run_scan`.
        error_text = _background_error_text(exc)
        logger.warning("api.apply_failed", error=error_text)
        with state.lock:
            state.apply_status = ApplyStatus(
                status="failed", started_at=started_at, finished_at=time.time(), error=error_text
            )
        if not isinstance(exc, Exception):
            raise
        return

    with state.lock:
        state.apply_status = ApplyStatus(
            status="completed",
            items_processed=report.files_processed,
            items_total=report.files_processed,
            started_at=started_at,
            finished_at=time.time(),
            result=report,
        )


# --- MCP control surface (R7) -----------------------------------------------------------------
#
# The only two functions `reclaim.mcp` is allowed to call to select or execute against real
# candidates -- everything else it needs (scan trigger/status, `list_candidates` above) already
# exists as a public function on this module. Kept here, not in `reclaim.mcp`, so the AST-level
# "never imports reclaim.executor/send2trash" guarantee `evals/test_mcp_safety_gate.py` proves
# for that package (mirroring `evals/test_ai_safety_gate.py`'s guarantee for `reclaim.ai`) has
# something to actually be true about: `reclaim.mcp` calls these, it never touches
# `apply_batch`/`send2trash` itself.


def scan_id_for_state(state: AppState) -> str:
    """A stable, citable identifier for the scan currently reflected in `state`'s index --
    `reclaim.mcp`'s `scan`/`list_candidates`/`preview_apply` tools return this so a later
    `delete` call can prove it's still talking about the SAME scan, not a stale one. Wraps
    `AppState.scan_generation` (an internal staleness-detection counter, ADR-0025) rather than
    inventing a second identifier -- `scan_generation` already increments exactly once per
    completed (or cancelled-with-partial-data, see `run_scan`) scan and never otherwise, which is
    exactly the "changed since" semantics a citable scan id needs."""
    return f"scan-{state.scan_generation}"


def is_current_scan_id(state: AppState, scan_id: str) -> bool:
    """True only if `scan_id` names the scan generation `state`'s index currently reflects.
    `False` covers both a genuinely unknown id and a real-but-superseded one (a newer scan
    completed since) -- `reclaim.mcp` treats both identically: refuse, never guess which one was
    meant."""
    return scan_id == scan_id_for_state(state)


def candidates_for_planning(state: AppState) -> list[Candidate]:
    """The same validator-filtered candidate universe `select_candidates_for_selector` reads
    (single-flight cache, scope-filtered), for `reclaim.mcp.planner`: the planner groups it into
    whole selections, and the MCP tool re-derives each one through the selector before handing
    out its hash, so a plan can only ever name what `delete` would execute."""
    with ScanIndex(state.db_path) as index:
        return list(_cached_all_candidates(index, state))


def select_candidates_for_selector(
    state: AppState, *, tier: str, rule_id_or_category: str
) -> list[Candidate]:
    """The ONLY candidate-selection function `reclaim.mcp` ever calls -- selects from the same
    deterministic candidate universe `_all_candidates` builds for every other read surface
    (Overview, Candidates tab, one-click clean), filtered to `tier` and a single
    `rule_id_or_category` value matched against EITHER `Candidate.category` (a fine-grained
    detector rule id, e.g. "windows_temp") OR `Candidate.category_group` (a coarse grouping,
    e.g. "temp_and_browser_caches") -- never against a path. This is the structural fix R7
    exists for: there is no parameter here, or anywhere downstream of it, that accepts a raw
    filesystem path (contrast `ApplyRequest.paths`, which this function deliberately has no
    equivalent of).

    Raises `ValueError` for an unrecognized `tier` -- same contract `list_candidates`'s callers
    already get from `_TIER_SELECTIONS[tier]`, just raised explicitly here instead of relying on
    a bare `KeyError` propagating (the caller is `reclaim.mcp`, not an HTTP route with its own
    tier validation, so this function must be the one to fail clearly)."""
    if tier not in _TIER_SELECTIONS:
        raise ValueError(f"tier must be one of {sorted(_TIER_SELECTIONS)} (got {tier!r})")
    # Single-flight cache, not a private `_all_candidates` pass: with a warm-up in flight this
    # blocks on `candidates_cache_lock` and reuses its result instead of starting a second
    # whole-index dedup pass on the same index (incident 2026-10-08). Deliberately NOT a
    # not-warm refusal: a scoped MCP scan never auto-warms, so refusing would make preview_apply
    # unusable until someone warmed by hand. Scope-filtered identically to `_all_candidates`.
    # Known limit: a user cancel of the warm-up does not stop a selector already blocked
    # on the lock; once the warm-up ends cancelled, the selector computes the cache itself.
    with ScanIndex(state.db_path) as index:
        candidates = _cached_all_candidates(index, state)
    tiers = _TIER_SELECTIONS[tier]
    return [
        c
        for c in candidates
        if c.tier in tiers
        and (c.category == rule_id_or_category or c.category_group == rule_id_or_category)
    ]


def stale_selected_candidates(selected: Sequence[Candidate]) -> list[Candidate]:
    """MCP `delete` freshness check: the selected FILE candidates whose live `(dev, ino)`, size
    or mtime no longer match the scan-time baseline the (cached) candidate carries. One `stat`
    per file candidate, same comparison and exemptions as the executor's pre-flight
    (`size_or_mtime_changed_since_scan`: directories and baseline-less candidates exempt; a
    vanished path is not stale here, `apply_batch` reports it itself).

    `select_candidates_for_selector` reads the shared warm cache, so its recomputed
    `selection_hash` can no longer notice an on-disk change since the scan; this restores a
    refuse-before-executing check at the MCP layer instead of leaving only the executor's
    per-item skip as the backstop."""
    stale: list[Candidate] = []
    for candidate in selected:
        if candidate.is_dir or candidate.mtime == 0.0:
            continue
        check = check_identity_unchanged_since_scan(
            candidate.path,
            recorded_dev=candidate.dev,
            recorded_ino=candidate.ino,
            recorded_mtime=candidate.mtime,
            recorded_size_bytes=candidate.size_bytes,
        )
        if check.identity_changed or check.size_or_mtime_changed:
            stale.append(candidate)
    return stale


def mcp_execute_delete(
    state: AppState, selected: list[Candidate], watch: ExclusionWatch | None = None
) -> ApplyResponse:
    """Real, disk-mutating apply for `reclaim.mcp`'s `delete` tool -- the SAME `apply_batch`
    choke point every other real deletion in this codebase goes through (`run_apply` above,
    `cli._run_apply`), called synchronously (an MCP tool call is a single request/response, not
    a poll loop) rather than as a background task. `selected` must already be the fresh,
    freshly-hash-verified result of `select_candidates_for_selector` -- this function does not
    re-derive or re-validate a selection itself (`reclaim.mcp.server.delete` owns that sequencing
    so the hash-check-then-execute order is visible in one place, not split across two modules).

    Method is auto-resolved from the live mode exactly like `resolve_apply_selection` already
    does for the HTTP apply path -- safe mode only ever allows the Recycle Bin (`apply_batch`
    enforces this structurally regardless), so an MCP client never needs its own method
    selector.

    P0-K1a/M1 rebase fix (Q3, docs/AUDIT-2026-08.md): opens a fresh `ScanIndex` and passes it
    as `apply_batch`'s `scan_index=`, exactly like `run_apply` above -- without this, the
    top-level `(dev, ino)` identity check (`_top_level_identity_mismatch`) still runs
    unconditionally, but the full-subtree re-walk `_direct_delete_directory_mismatch` runs
    against every irreversible direct-delete DIRECTORY candidate is silently unavailable (see
    `_preflight_skip_reason`'s docstring: `scan_index is None` means "M1's subtree re-walk
    cannot run at all for this candidate"), which would leave the MCP `delete` tool with weaker
    protection than the HTTP `POST /api/apply` path for that one candidate shape."""
    method: QuarantineMethod = "recycle_bin" if state.live_mode == Mode.SAFE else "vault"
    watch = watch or exclusions.watch_for_run(state)
    with ScanIndex(state.db_path) as mcp_apply_scan_index:
        report = apply_batch(
            selected,
            safety=state.safety,
            apply=True,
            method=method,
            mode=state.live_mode,
            vault_dir=state.vault_dir,
            manifest_path=state.manifest_path,
            direct_delete_size_guard_bytes=state.config.safety.direct_delete_size_guard_bytes,
            direct_delete_size_guard_retention_days=(
                state.config.safety.direct_delete_size_guard_retention_days
            ),
            scan_index=mcp_apply_scan_index,
            exclusion_watch=watch,
            allowed_roots=resolve_allowed_apply_roots(state),
            # Invariant (docs/specs/assistant-mcp.md): assistant-initiated deletes are always
            # reversible -- vault or Recycle Bin, never a permanent delete.
            reversible_only=True,
        )
    return _apply_response(report)


# --- AI suggestions (recommend-only; ADR-0025) ------------------------------------------------


def has_scan_data(state: AppState) -> bool:
    """Whether this process's index has any scanned records at all -- `POST /api/ai/analyze`'s
    precondition check, kept in `service` (not `routes`) so `routes.py` never needs to import
    `ScanIndex` directly, matching every other route's "call into service, stay thin" shape."""
    with ScanIndex(state.db_path) as index:
        return index.has_any_records()


# Reclaim isn't published to PyPI (installed via the Windows setup file, not `pip`), so a
# blanket "pip install reclaim[ai]" instruction is actively wrong for that audience -- most of
# this tool's real users. There is currently no way to add the AI component to an already-
# installed copy at all (see ADR-0029 for the planned fix -- a bundled/downloaded AI runtime,
# not yet built); this message says so honestly instead of pointing at a command that will just
# fail. The `uv sync --extra ai` instruction is real and correct, but only for the source-
# checkout audience it's scoped to below.
_AI_UNAVAILABLE_REASON = (
    "AI features need extra ML components that aren't included in this installer. There's no "
    f"way to add them to an installed copy of {PRODUCT_NAME} yet -- this is a known gap (see the "
    f"project's ADRs), not a setting you're missing. If you're running {PRODUCT_NAME} from a "
    f"source "
    "checkout instead of the installer, add them with `uv sync --extra ai`."
)


def _ai_unavailable_status_out() -> AIAnalysisStatusOut:
    return AIAnalysisStatusOut(
        status="unavailable",
        unavailable_reason=_AI_UNAVAILABLE_REASON,
        scan_generation=None,
        stale=False,
        started_at=None,
        finished_at=None,
        error=None,
        tracks_run=[],
        tracks_skipped=[],
        files_considered={},
        files_capped={},
    )


def to_ai_status_out(
    status: AIAnalysisStatus, *, current_scan_generation: int
) -> AIAnalysisStatusOut:
    """Pure formatter -- mirrors `to_scan_status_out`'s role for `ScanStatus`. `stale` is true
    only once a NEWER scan generation exists than the one this status's analysis covered."""
    stale = status.scan_generation is not None and status.scan_generation != current_scan_generation
    return AIAnalysisStatusOut(
        status=status.status,
        unavailable_reason=None,
        scan_generation=status.scan_generation,
        stale=stale,
        started_at=status.started_at,
        finished_at=status.finished_at,
        error=status.error,
        tracks_run=list(status.tracks_run),
        tracks_skipped=[
            AITrackSkipOut(track=track, reason=reason) for track, reason in status.tracks_skipped
        ],
        files_considered=dict(status.files_considered),
        files_capped=dict(status.files_capped),
    )


def ai_status_out(state: AppState) -> AIAnalysisStatusOut:
    """`GET /api/ai/status`'s body -- checks `ai_orchestration.ai_extra_available()` FIRST, before
    touching any in-memory analysis state, so a core-only install reports "unavailable"
    immediately rather than a stale/never-run "idle"."""
    if not ai_orchestration.ai_extra_available():
        return _ai_unavailable_status_out()
    with state.lock:
        status = state.ai_status
        current_generation = state.scan_generation
    return to_ai_status_out(status, current_scan_generation=current_generation)


def _fail_ai_analysis(
    state: AppState, *, scan_generation: int, started_at: float, error: str
) -> None:
    with state.lock:
        state.ai_status = AIAnalysisStatus(
            status="failed",
            scan_generation=scan_generation,
            started_at=started_at,
            finished_at=time.time(),
            error=error,
        )


def run_ai_analysis(state: AppState, scan_generation: int, started_at: float) -> None:
    """Background-task body for `POST /api/ai/analyze` -- same threading/locking posture as
    `run_scan` (Starlette dispatches sync background tasks on its own worker threadpool, so this
    never blocks the event loop; `state.lock` guards every read/write of `ai_status`/
    `ai_clusters` against a concurrent `GET /api/ai/status` poll).

    A failure here (including "no scan root recorded for this session") is recorded on
    `ai_status` (surfaced via the status endpoint), never raised into the background-task
    machinery where it would just be logged and lost -- identical posture to `run_scan`."""
    with state.lock:
        root = state.scan_status.root
    if root is None:
        _fail_ai_analysis(
            state,
            scan_generation=scan_generation,
            started_at=started_at,
            error="no scan root recorded for this server session — run a new scan before "
            "analyzing with AI",
        )
        return

    try:
        with ScanIndex(state.db_path) as index:
            records = [
                r for r in index.full_inventory(under=root) if not is_below_opaque_dir(r.path)
            ]
        with analysis_cancel.cancelled_by(state.ai_cancel_event):
            analysis = ai_orchestration.run_ai_analysis(records=records, safety=state.safety)
            analysis_cancel.stop_if_asked()
    except analysis_cancel.AnalysisCancelled:
        logger.info("api.ai_analysis_cancelled")
        _fail_ai_analysis(
            state,
            scan_generation=scan_generation,
            started_at=started_at,
            error="The excluded folders changed while the analysis ran. Start it again.",
        )
        return
    except BaseException as exc:  # broad on purpose: a background-task exception must surface via
        # the status endpoint, never crash silently into Starlette's background-task machinery.
        # BaseException, re-raised below when it is not an Exception: see `run_scan`.
        error_text = _background_error_text(exc)
        logger.warning("api.ai_analysis_failed", error=error_text)
        _fail_ai_analysis(
            state, scan_generation=scan_generation, started_at=started_at, error=error_text
        )
        if not isinstance(exc, Exception):
            raise
        return

    with state.lock:
        state.ai_clusters = analysis.clusters
        state.ai_status = AIAnalysisStatus(
            status="completed",
            scan_generation=scan_generation,
            started_at=started_at,
            finished_at=time.time(),
            tracks_run=list(analysis.tracks_run),
            tracks_skipped=[(skip.track, skip.reason) for skip in analysis.tracks_skipped],
            files_considered=dict(analysis.files_considered),
            files_capped=dict(analysis.files_capped),
        )


def _ai_suggestion_out(cluster: AICluster) -> AISuggestionOut:
    presented = presentation.present_cluster(cluster)
    members = [
        AIClusterMemberOut(
            path=member.path.as_posix(),
            size_bytes=member.size_bytes,
            size_human=format_bytes(member.size_bytes),
            is_recommended_keep=member.is_recommended_keep,
            position=member.position,
        )
        for member in cluster.members
    ]
    return AISuggestionOut(
        cluster_id=presented.cluster_id,
        track=presented.track.value,
        headline=presented.headline,
        detail_lines=list(presented.detail_lines),
        is_suggestion=presented.is_suggestion,
        browse_only_note=presented.browse_only_note,
        keep_path=presented.keep_path,
        technical_detail=presented.technical_detail,
        members=members,
    )


def build_ai_suggestions(state: AppState) -> AISuggestionsResponse:
    """`GET /api/ai/suggestions`'s body -- calls `reclaim.ai.presentation.present_cluster` per
    cached `AICluster`; no `AICluster`/`AIClusterMember` object ever crosses the Pydantic
    response boundary (`AISuggestionOut` is a hand-mapped shape, not a pass-through)."""
    if not ai_orchestration.ai_extra_available():
        return AISuggestionsResponse(
            status="unavailable",
            unavailable_reason=_AI_UNAVAILABLE_REASON,
            stale=False,
            suggestions=[],
        )
    with state.lock:
        status = state.ai_status
        current_generation = state.scan_generation
        clusters = list(state.ai_clusters)
    stale = status.scan_generation is not None and status.scan_generation != current_generation
    return AISuggestionsResponse(
        status=status.status,
        unavailable_reason=None,
        stale=stale,
        suggestions=[_ai_suggestion_out(cluster) for cluster in clusters],
    )


# --- Quarantine / restore --------------------------------------------------------------------


def _recycle_bin_restore_message(count: int) -> str:
    """Verbatim wording from `executor.RecycleBinRestoreUnsupportedError`'s message (reproduced
    here, not reworded) so the quarantine *listing* view can show it before a restore is ever
    attempted. `POST /api/restore/{batch_id}` additionally surfaces the real exception (raised
    by `executor.restore_batch` itself) when a restore is actually attempted against such a
    batch — this string is a display-only preview of that same, real message, not a
    replacement for it."""
    return (
        f"this batch contains {count} Recycle-Bin-quarantined file(s); restore them manually "
        "via Windows Explorer's Recycle Bin — automated restore isn't supported for this method"
    )


def _direct_delete_restore_message(count: int) -> str:
    """Verbatim wording from `executor.DirectDeleteRestoreImpossibleError`'s message — same
    display-only-preview relationship to the real exception as `_recycle_bin_restore_message`
    above, kept distinct (never reworded to match) per ADR-0001: a direct-delete entry's
    situation is more final than a Recycle-Bin one, and the message says so."""
    return (
        f"this batch contains {count} permanently-deleted file(s) (retention=none for their "
        "category) — there is nothing to restore, they were not quarantined"
    )


def _bytes_left(entry: QuarantineManifestEntry) -> int:
    return max(0, entry.size_bytes - entry.vault_lost_bytes)


def _quarantine_item_out(entry: QuarantineManifestEntry, git_note: str | None) -> QuarantineItemOut:
    return QuarantineItemOut(
        original_path=entry.original_path.as_posix(),
        size_bytes=_bytes_left(entry),
        size_human=format_bytes(_bytes_left(entry)),
        note=incomplete_copy_note(entry),
        git_note=git_note,
        category=entry.category,
        category_group=entry.category_group,
        rationale=entry.rationale,
        tier=entry.tier,
        method=entry.method,
        restored=entry.restored,
        restored_at=entry.restored_at,
    )


def recovery_status(state: AppState) -> RecoveryStatusResponse:
    """Read-only dashboard surface for ADR-0026's crash recovery: previews what `reclaim
    recover --apply` would do without writing anything (`compute_reconciliation` makes zero
    manifest mutations — safe to call on every dashboard load). A real fix (writing the
    reconciling manifest records) still requires the explicit `reclaim recover --apply` CLI
    command — this endpoint only ever reports, matching every other read endpoint in this
    module."""
    report = compute_reconciliation(
        manifest_path=state.manifest_path, vault_dir=state.vault_dir, compare=False
    )
    pending = [
        RecoveryItemOut(
            operation=item.operation,
            batch_id=item.batch_id,
            original_path=str(item.original_path),
            outcome=item.outcome,
            detail=item.detail,
        )
        for item in report.reconciled
    ]
    return RecoveryStatusResponse(
        scanned_intents=report.scanned_intents,
        already_resolved=report.already_resolved,
        pending=pending,
        has_needs_review=bool(report.kept_copies)
        or any(item.outcome == "needs_review" for item in report.reconciled),
        kept_copies=[
            KeptCopyOut(
                original_path=str(kept.original_path),
                vault_path=str(kept.vault_path),
                reason=kept.reason,
                original_state=kept.original_state,
            )
            for kept in report.kept_copies
        ],
    )


_GIT_NOTES: dict[agent_artifacts.GitState, str] = {
    "lacks git": "The files are back, but git does not work in this folder.",
    "repository away": (
        "The files are back, but the git repository of this folder is not where it was."
    ),
    "unproven": "The files are back, but it is not proven that git works in this folder.",
    "excluded": (
        "The files are back without git. The folder is excluded now, or could not be checked, so "
        "nothing is done in it."
    ),
}


def _git_note(state: AppState, entry: QuarantineManifestEntry) -> str | None:
    if not entry.restored or entry.category != agent_artifacts.CAT_WORKTREE or entry.git_closed:
        return None
    found = agent_artifacts.git_state(entry.original_path, state.safety, entry.git_connected)
    # An excluded folder is not looked at: only the record says that git is missing there.
    if found == "excluded" and entry.git_connected is not False:
        return None
    return _GIT_NOTES.get(found)


def list_quarantine_batches(state: AppState) -> QuarantineListResponse:
    """Reads the manifest directly via the public `QuarantineManifestEntry` model (the same
    JSONL shape `executor.py` writes) and folds to latest-per-(batch_id, path) for display.

    This fold is a read-only UI projection, deliberately reimplemented here rather than
    imported from `executor._latest_entries_for_batch` — that helper is private to
    `executor.py` and this module only ever imports executor's public surface, per the task
    boundary ("only import and orchestrate them"). The folding *rule* (last JSONL line per key
    wins) is the same documented contract as the manifest's own append-only format, not a
    reinterpretation of it.
    """
    entries = read_manifest_entries(state.manifest_path)
    latest: dict[tuple[str, str], QuarantineManifestEntry] = {}
    for entry in entries:
        latest[(entry.batch_id, entry.original_path.as_posix())] = entry
    for entry in cut_off_worktrees(state.manifest_path, state.vault_dir, time.time()):
        latest[(entry.batch_id, entry.original_path.as_posix())] = entry

    by_batch: dict[str, list[QuarantineManifestEntry]] = defaultdict(list)
    for entry in latest.values():
        by_batch[entry.batch_id].append(entry)

    batches: list[QuarantineBatchOut] = []
    for batch_id, batch_entries in by_batch.items():
        batch_entries.sort(key=lambda e: e.original_path.as_posix())
        vault_entries = [e for e in batch_entries if e.method == "vault"]
        recycle_bin_entries = [e for e in batch_entries if e.method == "recycle_bin"]
        direct_delete_entries = [e for e in batch_entries if e.method == "direct_delete"]
        bytes_total = sum(_bytes_left(e) for e in batch_entries)
        items = [_quarantine_item_out(e, _git_note(state, e)) for e in batch_entries]
        if vault_entries:
            # `restore_batch` (ADR-0004) restores every vault entry in a batch even if it also
            # contains direct_delete/recycle_bin entries — those are reported per-item as
            # restore_unsupported rather than blocking the whole batch, so the listing view only
            # blocks restore entirely when there is NOTHING restorable at all (below).
            restore_blocked_reason = None
        elif direct_delete_entries:
            # ADR-0001: checked first — a more final situation than a recycle-bin entry, and
            # `restore_batch` itself refuses on direct-delete entries before it ever reaches its
            # recycle-bin check, so the listing view's blocked-reason ordering matches that.
            restore_blocked_reason = _direct_delete_restore_message(len(direct_delete_entries))
        elif recycle_bin_entries:
            restore_blocked_reason = _recycle_bin_restore_message(len(recycle_bin_entries))
        else:
            restore_blocked_reason = None
        batches.append(
            QuarantineBatchOut(
                batch_id=batch_id,
                method=batch_entries[0].method,
                quarantined_at=min(e.quarantined_at for e in batch_entries),
                item_count=len(batch_entries),
                bytes_total=bytes_total,
                bytes_total_human=format_bytes(bytes_total),
                restored_count=sum(1 for e in batch_entries if e.restored),
                without_git_count=sum(1 for item in items if item.git_note is not None),
                left_count=sum(1 for e in vault_entries if not e.restored and not e.purged),
                can_restore=restore_blocked_reason is None,
                restore_blocked_reason=restore_blocked_reason,
                items=items,
            )
        )
    batches.sort(key=lambda b: b.quarantined_at, reverse=True)
    return QuarantineListResponse(batches=batches)


def restore_response(report: RestoreReport) -> RestoreResponse:
    items = [
        RestoreItemOut(
            original_path=item.original_path.as_posix(),
            size_bytes=item.size_bytes,
            succeeded=item.succeeded,
            already_restored=item.already_restored,
            error=item.error,
            restore_unsupported=item.restore_unsupported,
            incomplete=item.incomplete,
            note=item.note,
        )
        for item in report.items
    ]
    return RestoreResponse(
        batch_id=report.batch_id,
        items=items,
        files_processed=report.files_processed,
        files_succeeded=report.files_succeeded,
        files_failed=report.files_failed,
        files_unsupported=report.files_unsupported,
        bytes_restored=report.bytes_restored,
        bytes_restored_human=format_bytes(report.bytes_restored),
    )


def validate_restorable_batch(state: AppState, batch_id: str) -> int:
    """Synchronous pre-check for `POST /api/restore/{batch_id}` (fix/apply-progress-feedback) --
    runs the EXACT validation `restore_batch` itself performs before touching anything
    (`executor.resolve_restorable_entries`: batch lookup, the manifest-integrity/zip-slip-
    equivalent guard, the whole-call refusal when nothing is restorable) so a bad batch id,
    an unsupported method, or a corrupted manifest still gets an immediate 404/409/500 from the
    route, exactly as before this endpoint became a background-task + polling pattern. Raises the
    same typed exceptions `restore_batch` would; `routes.restore` translates them to HTTP.

    Returns the vault-entry count -- the real `items_total` the background task's progress will
    report against (see `RestoreStatus`'s docstring for why that's the right total, not the
    whole batch's item count)."""
    vault_entries, _direct_delete_entries, _recycle_bin_entries = resolve_restorable_entries(
        batch_id, manifest_path=state.manifest_path, vault_dir=state.vault_dir, safety=state.safety
    )
    return len(vault_entries)


def to_restore_status_out(status: RestoreStatus) -> RestoreStatusOut:
    """Pure formatter -- mirrors `to_apply_status_out`'s role for `ApplyStatus`."""
    return RestoreStatusOut(
        status=status.status,
        items_processed=status.items_processed,
        items_total=status.items_total,
        current_category=status.current_category,
        started_at=status.started_at,
        finished_at=status.finished_at,
        error=status.error,
        result=restore_response(status.result) if status.result is not None else None,
    )


def run_restore(state: AppState, batch_id: str, started_at: float) -> None:
    """Background-task body for `POST /api/restore/{batch_id}` (fix/apply-progress-feedback) --
    mirrors `run_apply`'s threading/locking posture exactly. `routes.restore` already ran
    `validate_restorable_batch` synchronously before scheduling this, so the typed restore
    exceptions below should not normally trigger here -- but the manifest could in principle
    change between that check and this call (e.g. a second restore of the same batch racing
    ahead), so they're still handled the same broad "record on `restore_status`, never crash the
    background task" way as any other failure, identical posture to `run_scan`/`run_apply`."""

    def _on_progress(items_processed: int, items_total: int, current_category: str) -> None:
        with state.lock:
            state.restore_status.items_processed = items_processed
            state.restore_status.items_total = items_total
            state.restore_status.current_category = current_category

    try:
        report = restore_batch(
            batch_id,
            manifest_path=state.manifest_path,
            vault_dir=state.vault_dir,
            safety=state.safety,
            on_progress=_on_progress,
        )
    except BaseException as exc:  # broad on purpose: see run_apply's identical reasoning above.
        error_text = _background_error_text(exc)
        logger.warning("api.restore_failed", batch_id=batch_id, error=error_text)
        with state.lock:
            state.restore_status = RestoreStatus(
                status="failed", started_at=started_at, finished_at=time.time(), error=error_text
            )
        if not isinstance(exc, Exception):
            raise
        return

    with state.lock:
        # `report.files_processed` counts EVERY entry in the batch (direct_delete/recycle_bin
        # included), but `items_total` has meant "restorable (vault) entry count" since this
        # status was first created in `routes.restore` -- `restore_batch`'s per-item progress
        # loop only ever iterates vault entries, never the pre-classified-unsupported ones (see
        # `RestoreItemResult.restore_unsupported`). Reusing the already-tracked total (last set
        # by `_on_progress` above, or the initial vault-entry count if the batch was empty)
        # keeps `items_total` consistent end-to-end instead of silently redefining it to a
        # bigger number on completion -- a real, verifier-caught bug for any mixed-method batch
        # (e.g. the 2026-07-17 real batch: 7 vault entries alongside 23,565 direct_delete ones).
        final_total = state.restore_status.items_total
        state.restore_status = RestoreStatus(
            status="completed",
            items_processed=final_total,
            items_total=final_total,
            started_at=started_at,
            finished_at=time.time(),
            result=report,
        )


# --- Stage 2: mode + first-run --------------------------------------------------------------


def mode_status(state: AppState) -> ModeStatusResponse:
    return ModeStatusResponse(
        mode=state.live_mode, required_power_confirmation=REQUIRED_POWER_MODE_CONFIRMATION
    )


def switch_mode_to_power(state: AppState, request: PowerModeRequest) -> ModeStatusResponse:
    """Raises `ModeSwitchDeniedError` (translated to a 400 by routes.py) if
    `request.confirmation_text` doesn't exactly match the required phrase — mode stays safe,
    nothing is logged."""
    switch_to_power_mode(request.confirmation_text, log_path=state.mode_log_path)
    return ModeStatusResponse(
        mode=state.live_mode, required_power_confirmation=REQUIRED_POWER_MODE_CONFIRMATION
    )


def switch_mode_to_safe(state: AppState) -> ModeStatusResponse:
    switch_to_safe_mode(log_path=state.mode_log_path)
    return ModeStatusResponse(
        mode=state.live_mode, required_power_confirmation=REQUIRED_POWER_MODE_CONFIRMATION
    )


# --- P0-2 fix (2026-08 audit): in-app category settings --------------------------------------


def _category_setting_out(group: str, config: CategoriesConfig) -> CategorySettingOut:
    plain_label, safety_reason = plain_language_category(group)
    description = safety_reason if safety_reason is not None else category_label(group)
    return CategorySettingOut(
        category_group=group,
        category_label=plain_label,
        description=description,
        enabled=getattr(config, group).enabled,
        forced_off_in_safe_mode=group in SAFE_MODE_FORCED_OFF_CATEGORY_GROUPS,
    )


def settings_categories(state: AppState) -> SettingsResponse:
    """Every category's current on-disk `enabled` flag (from `state.config`, i.e. exactly what
    `config.toml` says -- NOT `state.effective_config`'s SAFE-mode-resolved view) plus enough
    plain-language context for the Settings tab to render a real description, not just a raw
    category id. Iterates `CategoriesConfig.model_fields` (not a hand-maintained list) so a
    future category is picked up here automatically."""
    with state.lock:
        config = state.config.categories
    return SettingsResponse(
        categories=[_category_setting_out(group, config) for group in CategoriesConfig.model_fields]
    )


def update_category_setting(state: AppState, category: str, *, enabled: bool) -> SettingsResponse:
    """Toggles one category's `enabled` flag, both on disk (`state.config_path`, so it survives
    past this process) and in memory (`state.config`, so it takes effect immediately without a
    restart -- the same "no restart needed" posture `POST /api/mode/power|safe` already has).
    Raises `ValueError` for a `category` that isn't a real `CategoriesConfig` field.

    Also invalidates `state.candidates_cache` (perf/dedup-cache, docs/AUDIT-2026-08.md P0-3):
    that cache is keyed ONLY on `scan_generation`, which a category toggle never bumps, so
    without this a warmed cache would keep serving the pre-toggle tier classification -- directly
    contradicting the "takes effect immediately" claim above for the common case where the
    dashboard was already loaded once before the toggle. Cleared via the dedicated
    `candidates_cache_lock` (not `state.lock`, which only guards `state.config` here) so this
    never blocks on, or is blocked by, an in-flight `_cached_all_candidates` recompute."""
    if category not in CategoriesConfig.model_fields:
        raise ValueError(f"unknown category {category!r}")
    with state.config_lock:
        written = set_category_enabled(state.config_path, category, enabled=enabled)
        with state.lock:
            updated_category = getattr(state.config.categories, category).model_copy(
                update={"enabled": enabled}
            )
            new_categories = state.config.categories.model_copy(update={category: updated_category})
            state.config = state.config.model_copy(update={"categories": new_categories})
        exclusions.own_write(state, written)
    with state.candidates_cache_lock:
        state.candidates_cache = None
        state.candidates_clusters_cache = None
        state.candidates_cache_generation = None
    return settings_categories(state)


# BH5 (2026-08-26 audit): the Settings-tab side of the fix -- see config.py's
# set_notifications_enabled docstring for why this was missing and what it closes.


# ADR-0059: the excluded folders.


def exclusion_settings(state: AppState) -> ExclusionsOut:
    with state.lock:
        config = state.config
    return ExclusionsOut(
        entries=[ExclusionOut(**asdict(e)) for e in listed_exclusions(config)],
        config_path=str(state.config_path),
        problem=state.config_problem,
    )


def add_exclusion(state: AppState, path: str) -> ExclusionChangeOut:
    """Writes the folder to config.toml and takes it into use before returning."""
    with state.config_lock:
        # before the write: a restart between the two still tidies the index
        made = exclusions.mark_collapse_pending(state)
        added = None
        try:
            added = add_excluded_folder(state.config_path, path)
        finally:
            if made and (added is None or not added.changed):
                exclusions.drop_collapse_marker(state)
        return _exclusion_change(
            state,
            folder=added.folder,
            changed=added.changed,
            covered_by=added.covered_by,
            real_place=added.real_place,
        )


def remove_exclusion(state: AppState, entry: str) -> ExclusionChangeOut:
    with state.config_lock:
        removed = remove_excluded_folder(state.config_path, entry)
        return _exclusion_change(
            state,
            folder=removed.folder,
            changed=True,
            covered_by=removed.covered_by,
            real_place=removed.bare_place,
        )


def _exclusion_change(
    state: AppState,
    *,
    folder: str,
    changed: bool,
    covered_by: str | None,
    real_place: str | None = None,
) -> ExclusionChangeOut:
    notes = exclusions.refresh_config(state)
    if state.config_problem is not None:  # written, but not read back: the banner says why
        notes.append(state.config_problem)
    return ExclusionChangeOut(
        **exclusion_settings(state).model_dump(),
        folder=folder.replace("/", "\\"),
        changed=changed,
        covered_by=_shown_entry(covered_by),
        real_place=None if real_place is None else real_place.replace("/", "\\"),
        notes=notes,
    )


def _shown_entry(entry: str | None) -> str | None:
    folder = None if entry is None else plain_folder(entry)
    return entry if folder is None else folder.replace("/", "\\")


def notifications_settings(state: AppState) -> NotificationsSettingOut:
    with state.lock:
        notifications = state.config.notifications
    return NotificationsSettingOut(
        enabled=notifications.enabled, disk_threshold_percent=notifications.disk_threshold_percent
    )


def update_notifications_setting(state: AppState, *, enabled: bool) -> NotificationsSettingOut:
    """Toggles `[notifications] enabled`, both on disk (survives past this process, and is what
    the Task-Scheduler-invoked `reclaim check-disk-space` actually reads) and in memory (so a
    follow-up `GET /api/settings/notifications` in the same process reflects it immediately) --
    same two-write posture as `update_category_setting` above.

    The Windows task goes with it. If it cannot be registered, the setting is rolled back and the
    typed error propagates: it must never say "on" with nothing behind it. A source run has no
    task to schedule and keeps the setting. A task that cannot be removed does no harm (the check
    itself does nothing while alerts are off): it stays off, and `task_problem` tells the user."""
    with state.lock:
        previous = state.config.notifications.enabled
    with state.config_lock:
        written = set_notifications_enabled(state.config_path, enabled=enabled)
        exclusions.own_write(state, written)
    problem = ""
    try:
        problem = disk_schedule.switch(
            on=enabled,
            exe_path=autoclean_exe_path(),
            runner=autoclean_schtasks_runner(),
            query_runner=autoclean_query_runner(),
        )
    except autoclean_schedule.NotAnInstalledBuildError:
        logger.info("notifications.no_task_on_a_source_run")
    except autoclean_schedule.AutoCleanScheduleError:
        with state.config_lock:
            written = set_notifications_enabled(state.config_path, enabled=previous)
            exclusions.own_write(state, written)
        raise
    with state.lock:
        updated_notifications = state.config.notifications.model_copy(update={"enabled": enabled})
        state.config = state.config.model_copy(update={"notifications": updated_notifications})
    return notifications_settings(state).model_copy(update={"task_problem": problem or None})


def growth_alert_settings(state: AppState) -> GrowthAlertSettingOut:
    with state.lock:
        growth = state.config.growth
    return GrowthAlertSettingOut(enabled=growth.alert_enabled, collection_enabled=growth.enabled)


def update_growth_alert_setting(state: AppState, *, enabled: bool) -> GrowthAlertSettingOut:
    """Toggles `[growth] alert_enabled` (the opt-in anomaly toast), on disk (what the
    Task-Scheduler-invoked `reclaim check-disk-space` reads) and in memory, same two-write
    posture as `update_notifications_setting`. Never touches `[growth] enabled`."""
    with state.config_lock:
        written = set_growth_alert_enabled(state.config_path, enabled=enabled)
        with state.lock:
            updated_growth = state.config.growth.model_copy(update={"alert_enabled": enabled})
            state.config = state.config.model_copy(update={"growth": updated_growth})
        exclusions.own_write(state, written)
    return growth_alert_settings(state)


def first_run_status(state: AppState) -> FirstRunStatusResponse:
    acknowledged = first_run_is_acknowledged(state.first_run_state_path)
    return FirstRunStatusResponse(acknowledged=acknowledged)


def acknowledge_first_run_screen(state: AppState) -> FirstRunStatusResponse:
    acknowledge_first_run(state.first_run_state_path)
    return FirstRunStatusResponse(acknowledged=True)


# --- Update check (opt-in; see PRIVACY.md's "Updates" section and reclaim.update_check) --------


def check_for_update_status(state: AppState) -> UpdateCheckResponse:
    """Backs `GET /api/update-check`. Checks `state.effective_config.update_check.enabled`
    FIRST — when the feature is off (the default; see PRIVACY.md), returns immediately with
    `status="disabled"` and `reclaim.update_check.check_for_update` is never called, so this
    request makes zero network calls. When on, delegates to that module's own cache/timeout/
    error handling (see its docstring) — this function itself never raises, matching that
    module's own no-raise guarantee."""
    current_version = installed_version()
    if not state.effective_config.update_check.enabled:
        return UpdateCheckResponse(
            enabled=False,
            status="disabled",
            current_version=current_version,
            latest_version=None,
            update_available=False,
            release_url=update_check.RELEASES_PAGE_URL,
        )
    result = update_check.check_for_update(current_version=current_version)
    return UpdateCheckResponse(
        enabled=True,
        status=result.status,
        current_version=result.current_version,
        latest_version=result.latest_version,
        update_available=result.update_available,
        release_url=result.release_url,
    )


# --- G25: bug-report diagnostics ----------------------------------------------------------------


def installed_version() -> str:
    """Resolves the installed `reclaim` distribution version (same source `pip show`/`uv pip
    show` use) — one definition shared by the FastAPI app's own `version=` (see `api.app`) and
    the diagnostics endpoint below, rather than two places that could drift. Falls back to
    `"dev"` for a source checkout with no installed distribution record (e.g. running straight
    out of the repo without `uv tool install .`/`pip install -e .`) — this must never raise.
    """
    try:
        return metadata.version("reclaim")
    except metadata.PackageNotFoundError:
        return "dev"


_DIAGNOSTICS_TAIL_LINES = 200


def _read_log_tail(log_path: Path, *, max_lines: int = _DIAGNOSTICS_TAIL_LINES) -> str:
    """Last `max_lines` lines of the persistent log file, or an explanatory placeholder if it
    doesn't exist yet (a fresh install that hasn't logged anything, or a log path override that
    was never written to). Reads the whole file rather than seeking from the end — the file is
    capped at a few MB by `logging_config`'s rotation, so this is cheap, and correctness (never
    splitting a multi-byte UTF-8 sequence by seeking to an arbitrary byte offset) matters more
    here than shaving a read of an already-small file."""
    if not log_path.exists():
        return "(no log file yet — nothing has been logged this install)"
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    tail = lines[-max_lines:]
    return "\n".join(tail) if tail else "(log file is empty)"


def build_diagnostics(state: AppState) -> DiagnosticsResponse:
    """Assembles everything the dashboard's "Copy diagnostics" button hands the user for a bug
    report: paths, counts, and version/mode metadata only — never file content or OCR'd text
    (see `DiagnosticsResponse`'s docstring and PRIVACY.md)."""
    return DiagnosticsResponse(
        reclaim_version=installed_version(),
        mode=state.live_mode,
        ai_extra_installed=ai_orchestration.ai_extra_available(),
        os_version=platform.platform(),
        log_path=str(state.log_path),
        log_tail=_read_log_tail(state.log_path),
    )


# --- R2: Anthropic API key settings + per-category LLM explanations ----------------------------


def anthropic_key_status(state: AppState) -> AnthropicKeyStatusResponse:
    configured = anthropic_key_store.has_key(state.anthropic_key_path)
    return AnthropicKeyStatusResponse(configured=configured)


def set_anthropic_key(
    state: AppState, payload: SetAnthropicKeyRequest
) -> AnthropicKeyStatusResponse:
    anthropic_key_store.store_key(payload.api_key, state.anthropic_key_path)
    return AnthropicKeyStatusResponse(configured=True)


def delete_anthropic_key(state: AppState) -> AnthropicKeyStatusResponse:
    anthropic_key_store.delete_key(state.anthropic_key_path)
    return AnthropicKeyStatusResponse(configured=False)


def check_anthropic_key(
    state: AppState, payload: TestAnthropicKeyRequest
) -> TestAnthropicKeyResponse:
    """Backs the Settings tab's "Test key" button. Validates `payload.api_key` when given
    (testing a candidate key BEFORE it's saved), or re-validates the already-stored key when
    omitted — see `TestAnthropicKeyRequest`'s docstring. Never raises out to the route: a
    network failure degrades to `valid=False` + a friendly message, the same "never a 500 from a
    best-effort check" posture `reclaim.update_check.check_for_update` already established."""
    api_key = payload.api_key
    if not api_key:
        try:
            api_key = anthropic_key_store.load_key(state.anthropic_key_path)
        except anthropic_key_store.DpapiError:
            logger.warning("ai.anthropic_key.load_failed_for_test")
            api_key = None
    if not api_key:
        return TestAnthropicKeyResponse(valid=False, message="No API key configured to test.")

    try:
        valid = category_explainer.validate_api_key(api_key)
    except category_explainer.AnthropicAPIError as exc:
        return TestAnthropicKeyResponse(valid=False, message=f"Could not reach Anthropic: {exc}")

    return TestAnthropicKeyResponse(
        valid=valid,
        message="Key is valid." if valid else "Anthropic rejected this key (unauthorized).",
    )


def _category_descriptor_for_group(
    category_group: str, candidates: Sequence[Candidate]
) -> category_explainer.CategoryDescriptor | None:
    """Builds R2's aggregate-only `CategoryDescriptor` from the SAME candidate list `build_
    summary`'s `_category_cards` already derives its cards from — never a second, independent
    read of individual file paths. `None` when nothing in the current candidate set matches
    `category_group` (an unrecognized id, or a category with zero items this scan)."""
    matching = [c for c in candidates if c.category_group == category_group]
    if not matching:
        return None

    tiers = {c.tier for c in matching}
    if tiers == {Tier.A}:
        tier_label = "A"
    elif tiers == {Tier.B}:
        tier_label = "B"
    else:
        tier_label = "both"

    retention_values = {c.retention_days for c in matching}
    retention_days = next(iter(retention_values)) if len(retention_values) == 1 else None

    return category_explainer.CategoryDescriptor(
        category_group=category_group,
        display_name=category_label(category_group),
        file_count=len(matching),
        total_size_bytes=sum(c.size_bytes for c in matching),
        tier=tier_label,
        retention_days=retention_days,
    )


def build_category_explanation(state: AppState, category_group: str) -> CategoryExplanationResponse:
    """`GET /api/ai/category-explanation/{category_group}`. Degrades gracefully in every
    failure mode (no scan data, no matching category, no API key, a corrupted key file, or a
    real Anthropic API failure) — every branch returns a typed `CategoryExplanationResponse`,
    never a raised exception reaching the route (see that response's own docstring) -- with
    one deliberate exception: a cold or stale candidates cache raises
    `CandidatesNotWarmError`, which the route turns into the typed 409 + courtesy warm-up."""
    with ScanIndex(state.db_path) as index:
        if not index.has_any_records():
            return CategoryExplanationResponse(
                status="unavailable",
                category_group=category_group,
                message="Run a scan first to see category explanations.",
                explanation=None,
                cached=False,
            )
    # Warm cache only (typed 409 via the route): a private `_all_candidates` pass here ran a
    # second whole-index dedup pass while a warm-up was in flight (incident 2026-10-08).
    candidates, _clusters = _read_warm_candidates_and_clusters(state)

    descriptor = _category_descriptor_for_group(category_group, candidates)
    if descriptor is None:
        return CategoryExplanationResponse(
            status="unavailable",
            category_group=category_group,
            message="No items in this category for the current scan.",
            explanation=None,
            cached=False,
        )

    try:
        api_key = anthropic_key_store.load_key(state.anthropic_key_path)
    except anthropic_key_store.DpapiError:
        # A corrupted/foreign-user key file degrades to "not configured" here rather than a
        # 500 -- the Settings tab is where a user would notice and re-enter their key.
        logger.warning(
            "ai.anthropic_key.load_failed_for_explanation", category_group=category_group
        )
        api_key = None

    try:
        result = category_explainer.explain_category(
            descriptor, api_key=api_key, cache_dir=state.ai_explanation_cache_dir
        )
    except category_explainer.AnthropicKeyMissingError as exc:
        return CategoryExplanationResponse(
            status="unavailable",
            category_group=category_group,
            message=str(exc),
            explanation=None,
            cached=False,
        )
    except category_explainer.AnthropicAPIError:
        logger.warning("ai.category_explainer.request_failed", category_group=category_group)
        return CategoryExplanationResponse(
            status="error",
            category_group=category_group,
            message="Could not reach Anthropic to generate an explanation. Try again shortly.",
            explanation=None,
            cached=False,
        )

    return CategoryExplanationResponse(
        status="ok",
        category_group=category_group,
        message=None,
        explanation=result.explanation,
        cached=result.cached,
    )


# --- Regenerable tier (ADR-0034) ---------------------------------------------------------------


class RegenerableCleanBusyError(RuntimeError):
    """Raised when a regenerable clean is already running in this process."""


_regenerable_clean_lock = threading.Lock()


def regenerable_clean_env(excluded_patterns: Sequence[str]) -> regenerable.RegenerableEnv:
    """Seam for tests: the real machine's roots/processes. The exclusions are its only input."""
    return regenerable.RegenerableEnv.from_os_environment(excluded_patterns)


def _regenerable_item_out(item: regenerable.RegenerableItemResult) -> RegenerableItemOut:
    return RegenerableItemOut(
        kind=item.kind,
        key=item.key,
        label=item.label,
        status=item.status,
        bytes_removed=item.bytes_removed,
        bytes_removed_human=format_bytes(item.bytes_removed),
        files_removed=item.files_removed,
        files_skipped_in_use=item.files_skipped_in_use,
        detail=item.detail,
        skipped_paths=item.skipped_paths,
        entries_failed=item.entries_failed,
        failed_paths=item.failed_paths,
        excluded=item.excluded,
    )


def _execute_regenerable_clean(
    *,
    apply: bool,
    excluded_patterns: Sequence[str],
    audit_log_path: Path | None,
    on_item_start: Callable[[str, str, bool], None] | None = None,
    on_item_done: Callable[[regenerable.RegenerableItemResult], None] | None = None,
    run_id: str | None = None,
    only_keys: frozenset[str] | None = None,
    pytest_temp: regenerable.PytestTempMode = "off",
    trigger: str = "unknown",
    time_budget_seconds: float | None = None,
    exclusion_watch: ExclusionWatch | None = None,
) -> RegenerableCleanResponse:
    """Runs the allow-list and shapes the report. The caller owns `_regenerable_clean_lock`.
    `pytest_temp` (ADR-0034 addendum) is "off" unless the caller was told the user opted in."""
    env = regenerable_clean_env(excluded_patterns)
    env.pytest_temp_mode = pytest_temp
    env.time_budget_seconds = time_budget_seconds
    if exclusion_watch is not None:
        env.exclusions_stop = exclusion_watch.stop_reason
    # ADR-0039: required (no default) so no caller can run the tier without stating its exclusions.
    env.excluded_patterns = tuple(excluded_patterns)
    report = regenerable.run_regenerable_clean(
        env,
        apply=apply,
        audit_log_path=audit_log_path
        if audit_log_path is not None
        else regenerable.DEFAULT_AUDIT_LOG_PATH,
        on_item_start=on_item_start,
        on_item_done=on_item_done,
        run_id=run_id,
        only_keys=only_keys,
        trigger=trigger,
    )
    percent_used: float | None = None
    if env.disk_anchor is not None:
        try:
            usage = shutil.disk_usage(env.disk_anchor)
            percent_used = usage.used / usage.total * 100.0 if usage.total else None
        except OSError:
            percent_used = None
    return RegenerableCleanResponse(
        run_id=report.run_id,
        apply=report.apply,
        items=[_regenerable_item_out(item) for item in report.items],
        bytes_removed=report.bytes_removed,
        bytes_removed_human=format_bytes(report.bytes_removed),
        files_skipped_in_use=report.files_skipped_in_use,
        entries_failed=report.entries_failed,
        disk_free_before_bytes=report.disk_free_before_bytes,
        disk_free_after_bytes=report.disk_free_after_bytes,
        disk_free_delta_bytes=report.disk_free_delta_bytes,
        percent_used_after=percent_used,
        duration_seconds=round(report.duration_seconds, 2),
        excluded=report.excluded,
        excluded_applied=regenerable.count_excluded_applied(
            report.applied_paths, env.excluded_patterns
        ),
        unfinished=report.unfinished_keys,
    )


def _pytest_temp_mode(state: AppState) -> regenerable.PytestTempMode:
    """The dashboard has no `--include-pytest-temp`: the category runs (preview and clean) only
    when the user turned `[regenerable] pytest_temp` on (ADR-0034 addendum)."""
    with state.lock:
        return "delete" if state.config.regenerable.pytest_temp else "off"


def run_regenerable_clean(
    state: AppState, *, apply: bool, audit_log_path: Path | None = None
) -> RegenerableCleanResponse:
    """Synchronous run, used for the `apply=false` preview (fast: a preview never runs a tool
    command, so it never waits on a lock). The real clean goes through
    `start_regenerable_clean`. Not an `apply_batch` call -- see ADR-0034 for why ADR-0023's
    safe-mode guarantees are unaffected."""
    if not _regenerable_clean_lock.acquire(blocking=False):
        raise RegenerableCleanBusyError("a clean is already running")
    try:
        return _execute_regenerable_clean(
            apply=apply,
            audit_log_path=audit_log_path,
            excluded_patterns=state.safety.exclusion_patterns,
            pytest_temp=_pytest_temp_mode(state),
        )
    finally:
        _regenerable_clean_lock.release()


@dataclass(slots=True)
class _RegenerableJob:
    run_id: str
    started_monotonic: float
    status: str = "running"  # running | done | failed
    items: list[RegenerableItemOut] = field(default_factory=list)
    current_key: str | None = None
    current_label: str | None = None
    current_waits_on_lock: bool = False
    current_started_monotonic: float = 0.0
    finished_monotonic: float | None = None
    report: RegenerableCleanResponse | None = None
    error: str | None = None


_regenerable_job: _RegenerableJob | None = None
_regenerable_job_lock = threading.Lock()  # guards `_regenerable_job` reads/writes only


def start_regenerable_clean(
    state: AppState, *, audit_log_path: Path | None = None
) -> RegenerableStartResponse:
    """Starts the real (`apply=true`) clean on a background thread and returns at once: uv's
    prune may wait up to `regenerable.UV_LOCK_WAIT_SECONDS` for its cache lock, which must never
    hold an HTTP request. Single-flight on `_regenerable_clean_lock` (the thread releases it)."""
    global _regenerable_job
    if not _regenerable_clean_lock.acquire(blocking=False):
        raise RegenerableCleanBusyError("a clean is already running")
    with state.config_lock:  # one list for the patterns and for the watch (ADR-0059)
        watch = exclusions.watch_for_run(state)
        excluded_patterns = state.safety.exclusion_patterns
    pytest_temp = _pytest_temp_mode(state)
    job = _RegenerableJob(run_id=uuid.uuid4().hex[:12], started_monotonic=time.monotonic())
    with _regenerable_job_lock:
        _regenerable_job = job

    def on_start(key: str, label: str, waits_on_lock: bool) -> None:
        with _regenerable_job_lock:
            job.current_key = key
            job.current_label = label
            job.current_waits_on_lock = waits_on_lock
            job.current_started_monotonic = time.monotonic()

    def on_done(item: regenerable.RegenerableItemResult) -> None:
        with _regenerable_job_lock:
            job.items.append(_regenerable_item_out(item))
            job.current_key = job.current_label = None
            job.current_waits_on_lock = False

    def work() -> None:
        response: RegenerableCleanResponse | None = None
        error: str | None = None
        try:
            response = _execute_regenerable_clean(
                apply=True,
                audit_log_path=audit_log_path,
                excluded_patterns=excluded_patterns,
                on_item_start=on_start,
                on_item_done=on_done,
                run_id=job.run_id,
                pytest_temp=pytest_temp,
                trigger="one-click",
                exclusion_watch=watch,
            )
        except Exception as exc:
            logger.warning("regenerable.job_failed", run_id=job.run_id, exc_info=True)
            error = f"{type(exc).__name__}: {exc}"[:300]
        except BaseException as exc:
            # A refusal (`RealProfileAccessError`) or SystemExit: without this `error` stays None
            # and the UI shows "failed" with no message. Recorded, then re-raised; the `finally`
            # below still releases the lock and publishes the terminal status.
            logger.warning("regenerable.job_aborted", run_id=job.run_id, exc_info=True)
            error = _background_error_text(exc)
            raise
        finally:
            # Release first, publish the terminal status second: a client that sees "done" can
            # immediately start the next clean without a spurious 409.
            _regenerable_clean_lock.release()
            with _regenerable_job_lock:
                job.report = response
                job.error = error
                job.status = "done" if error is None and response is not None else "failed"
                job.current_key = job.current_label = None
                job.finished_monotonic = time.monotonic()

    threading.Thread(target=work, name=f"regenerable-{job.run_id}", daemon=True).start()
    return RegenerableStartResponse(run_id=job.run_id, status="running")


def _regenerable_current_item_text(job: _RegenerableJob, now: float) -> str | None:
    if job.current_label is None:
        return None
    minutes = int((now - job.current_started_monotonic) // 60)
    if not job.current_waits_on_lock:
        return f"Cleaning {job.current_label}…"
    # Honest wording: while the tool runs we cannot tell "waiting for its lock" from "pruning".
    base = f"{job.current_label}: waiting for its cache lock if another process is using it"
    return f"{base}… {minutes} min" if minutes >= 1 else f"{base}…"


def get_regenerable_status() -> RegenerableStatusResponse:
    """Snapshot of the latest background clean (idle if none has run in this process)."""
    with _regenerable_job_lock:
        job = _regenerable_job
        if job is None:
            return RegenerableStatusResponse(
                status="idle",
                run_id=None,
                items=[],
                current_item=None,
                elapsed_seconds=0.0,
                report=None,
                error=None,
            )
        now = time.monotonic()
        end = job.finished_monotonic if job.finished_monotonic is not None else now
        return RegenerableStatusResponse(
            status=job.status,
            run_id=job.run_id,
            items=list(job.items),
            current_item=_regenerable_current_item_text(job, now),
            elapsed_seconds=round(end - job.started_monotonic, 1),
            report=job.report,
            error=job.error,
        )


def regenerable_clean_response(
    *,
    apply: bool,
    excluded_patterns: Sequence[str],
    audit_log_path: Path | None = None,
    only_keys: frozenset[str] | None = None,
    pytest_temp: regenerable.PytestTempMode = "off",
    trigger: str = "auto-clean",
    time_budget_seconds: float | None = None,
    exclusion_watch: ExclusionWatch | None = None,
) -> RegenerableCleanResponse:
    """State-free synchronous run shared by `reclaim auto-clean` (which blocks, so it may wait on
    uv's lock) and the preview: same shape, same audit log as the dashboard endpoint."""
    if not _regenerable_clean_lock.acquire(blocking=False):
        raise RegenerableCleanBusyError("a clean is already running")
    try:
        return _execute_regenerable_clean(
            apply=apply,
            audit_log_path=audit_log_path,
            excluded_patterns=excluded_patterns,
            only_keys=only_keys,
            pytest_temp=pytest_temp,
            trigger=trigger,
            time_budget_seconds=time_budget_seconds,
            exclusion_watch=exclusion_watch,
        )
    finally:
        _regenerable_clean_lock.release()


# --- Weekly auto-clean toggle (ADR-0034) ---------------------------------------------------------


def autoclean_schtasks_runner() -> autoclean_schedule.SchtasksRunner:
    """Seam for tests: the real `schtasks.exe` runner. Never takes caller input."""
    return autoclean_schedule.run_schtasks


def autoclean_query_runner() -> autoclean_schedule.PowerShellRunner:
    """Seam for tests: the real PowerShell (ScheduledTasks module) status-query runner."""
    return autoclean_schedule.run_powershell


def autoclean_exe_path() -> Path | None:
    """Seam for tests: `None` means "resolve the installed reclaim.exe" (a dev run then raises
    `NotAnInstalledBuildError`, which the endpoint reports as a 409 with an actionable message)."""
    return None


def autoclean_settings(state: AppState) -> AutoCleanSettingOut:
    """What the user chose (config) next to what Windows actually has (a live typed query)."""
    with state.lock:
        enabled = state.config.autoclean.enabled
    status = autoclean_schedule.query_task(runner=autoclean_query_runner())
    return AutoCleanSettingOut(
        enabled=enabled,
        task_registered=status.registered,
        task_name=status.task_name,
        task_state=status.state,
        last_run_time=status.last_run_time,
        last_result=status.last_result,
        next_run_time=status.next_run_time,
    )


def update_autoclean_setting(state: AppState, *, enabled: bool) -> AutoCleanSettingOut:
    """Turns weekly auto-clean on/off: config.toml AND the Windows scheduled task.

    ON: the flag is written first, then the task registered; if that fails (a non-installed dev
    build, Task Scheduler locked down, another install's task under the same name) the flag is
    rolled back and the typed `AutoCleanScheduleError` propagates -- config must never say "on"
    with no task behind it. OFF: only this install's own task is removed. One that Windows keeps
    is already neutralised by `auto-clean --scheduled`'s own enabled check, so the setting stays
    off and `task_problem` tells the user. A source run has no task of its own to remove."""
    with state.lock:
        previous = state.config.autoclean.enabled
    with state.config_lock:
        written = set_autoclean_enabled(state.config_path, enabled=enabled)
        exclusions.own_write(state, written)
    problem = ""
    try:
        problem = growth_schedule.switch_task(
            "weekly auto-clean",
            autoclean_schedule.task_name(),
            autoclean_schedule.build_task_xml,
            on=enabled,
            exe=autoclean_schedule.resolve_exe_path(autoclean_exe_path()),
            runner=autoclean_schtasks_runner(),
            query_runner=autoclean_query_runner(),
            diag=autoclean_schedule.default_diagnostic_log_path(),
        )
    except autoclean_schedule.AutoCleanScheduleError as exc:
        if enabled or not isinstance(exc, autoclean_schedule.NotAnInstalledBuildError):
            with state.config_lock:
                written = set_autoclean_enabled(state.config_path, enabled=previous)
                exclusions.own_write(state, written)
            raise
    _set_autoclean_in_memory(state, enabled=enabled)
    try:
        after = autoclean_settings(state)
    except (autoclean_schedule.TaskQueryError, OSError):
        # The change is made; only the look at the task failed. An error here would make the page
        # put the switch back.
        return AutoCleanSettingOut(
            enabled=enabled,
            task_registered=None,
            task_name=autoclean_schedule.task_name(),
            task_problem=problem or None,
        )
    return after.model_copy(update={"task_problem": problem or None})


def _set_autoclean_in_memory(state: AppState, *, enabled: bool) -> None:
    with state.lock:
        updated = state.config.autoclean.model_copy(update={"enabled": enabled})
        state.config = state.config.model_copy(update={"autoclean": updated})
