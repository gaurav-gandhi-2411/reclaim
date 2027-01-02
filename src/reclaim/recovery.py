from __future__ import annotations

import os
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import structlog

from reclaim import agent_artifacts
from reclaim.executor import (
    DEFAULT_MANIFEST_PATH,
    DEFAULT_VAULT_DIR,
    QuarantineManifestEntry,
    append_manifest_entries,
    fold_latest_manifest_entries,
    long_path,
    read_manifest_entries,
)
from reclaim.fsverify import copy_is_redundant, definitely_exists, entry_state, to_extended

logger = structlog.get_logger(__name__)

KeptOriginalState = Literal["matches", "differs", "missing", "unknown", "not_compared"]

# ADR-0026: an orphaned intent (a `phase="intent"` entry with no later `done`/`aborted`/
# `needs_review` entry sharing its `intent_id`) is reconciled by stating real, freshly-`os.stat`'d
# filesystem truth against the two locations the intent's `operation`/`method` implies — never by
# trusting the manifest's own (unconfirmed) claim about what happened. See `_source_and_target`.
ReconciliationOutcome = Literal["completed", "aborted", "needs_review"]


@dataclass(frozen=True, slots=True)
class ReconciledItem:
    intent_id: str
    operation: str
    batch_id: str
    original_path: Path
    vault_path: Path | None
    outcome: ReconciliationOutcome
    detail: str


@dataclass(frozen=True, slots=True)
class KeptVaultCopy:
    """A vault copy kept next to a source that could not be removed (ADR-0047). Written by
    `apply_batch` as a `phase="needs_review"` line with a `failure_reason`. Restore and purge read
    only `done` entries, so nothing else will ever touch it: it is never auto-purged and needs a
    person.

    `original_state` is taken fresh each time the copies are listed and decides what the person
    may do (ADR-0047 addendum): "matches" = the original is still there and holds every entry of
    the vault copy with byte-identical content (SHA-256 per file; the copy may be only a
    leftover part, after a failed removal), so the vault copy is a duplicate (compare, then
    delete one); anything else = the vault copy may be the ONLY copy of some or all of the
    bytes, so it must never be deleted blindly: "missing" (the original is gone), "differs"
    (the original is there but lost files or differs), "unknown" (the original could not be
    read). "not_compared" = the listing was made without comparing (the dashboard path and a
    plain `reclaim recover`: no content is read; treat it like "unknown"); `reclaim recover`
    compares only on `--compare`/`--compare-all`, and a plain run stats the original and reports
    "missing" when it is gone. There is no cache (ADR-0047 point 15)."""

    batch_id: str
    original_path: Path
    vault_path: Path
    reason: str
    original_state: KeptOriginalState = "unknown"


def _kept_original_state(original_path: Path, vault_path: Path) -> KeptOriginalState:
    """Fresh state of the original next to a kept vault copy; fail closed ("unknown"/"differs"
    never read as "matches")."""
    state = entry_state(to_extended(original_path))
    if state == "absent":
        return "missing"
    if state == "unknown":
        return "unknown"
    return "matches" if copy_is_redundant(original_path, vault_path, exact=False) else "differs"


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    scanned_intents: int
    already_resolved: int
    reconciled: tuple[ReconciledItem, ...]
    kept_copies: tuple[KeptVaultCopy, ...] = ()


def path_key(path: Path) -> str:
    """Case- and separator-normalised absolute form, for matching a user-given vault path."""
    return os.path.normcase(os.path.abspath(path))  # noqa: PTH100 -- string key, not a Path


def kept_vault_copies(
    manifest_path: Path,
    *,
    compare: bool = True,
    only: Collection[Path] | None = None,
    progress: Callable[[str], None] | None = None,
    stat_missing: bool = False,
) -> tuple[KeptVaultCopy, ...]:
    """Every `apply` `needs_review` line that records a `failure_reason` (so not the ones
    `reclaim recover` itself writes) whose vault copy is still definitely on disk.

    `compare=True` (the library default) hashes both sides every time. `compare=False` (the
    dashboard and the `reclaim recover` default) reads no content at all and reports
    `original_state="not_compared"`: file metadata cannot prove an original that some process
    holds open unchanged, so there is no cached shortcut (ADR-0047 point 15).

    `only` (with `compare=True`) restricts the comparison to the kept copies whose vault path is
    listed; every other copy is reported "not_compared". `progress` gets one line before and one
    after each comparison, so a long one is not silent. `stat_missing` (the `recover` listing)
    reports "missing" for a copy not compared whose original is gone, from one existence stat."""
    rows: list[tuple[QuarantineManifestEntry, Path, str]] = []
    for entry in read_manifest_entries(manifest_path):
        extra = entry.model_extra or {}
        reason = extra.get("failure_reason")
        if (
            entry.phase == "needs_review"
            and entry.operation == "apply"
            and reason
            and entry.vault_path is not None
            and definitely_exists(long_path(entry.vault_path))
        ):
            rows.append((entry, entry.vault_path, str(reason)))

    wanted = None if only is None else {path_key(p) for p in only}
    to_compare = [compare and (wanted is None or path_key(vault) in wanted) for _, vault, _ in rows]
    total = sum(to_compare)
    done = 0
    kept: list[KeptVaultCopy] = []
    for (entry, vault, reason), do_compare in zip(rows, to_compare, strict=True):
        state: KeptOriginalState = "not_compared"
        if (
            not do_compare
            and stat_missing
            and entry_state(to_extended(entry.original_path)) == "absent"
        ):
            state = "missing"  # one stat, no content read: the vault copy may be the only copy
        if do_compare:
            done += 1
            if progress is not None:
                progress(f"comparing kept copy {done}/{total}: {vault} ...")
            started = time.monotonic()
            state = _kept_original_state(entry.original_path, vault)
            if progress is not None:
                progress(f"  -> {state} ({time.monotonic() - started:.1f}s)")
        kept.append(KeptVaultCopy(entry.batch_id, entry.original_path, vault, reason, state))
    return tuple(kept)


def _resolved_intent_ids(entries: list[QuarantineManifestEntry]) -> set[str]:
    """`intent_id`s that already have a later `done`/`aborted`/`needs_review` entry — i.e. every
    intent this function has already been told the outcome of, whether by the operation that
    wrote it (the normal case) or by a prior `reclaim recover` run (the crash-recovery case)."""
    resolved: set[str] = set()
    for entry in entries:
        if entry.phase != "intent" and entry.intent_id is not None:
            resolved.add(entry.intent_id)
    return resolved


def _source_and_target(entry: QuarantineManifestEntry) -> tuple[Path | None, Path | None]:
    """The two real filesystem locations to stat when reconciling an orphaned intent, chosen by
    `operation` (which action this intent was for) and, for `operation="apply"`, `method` (only
    `vault` has a real, checkable target — `recycle_bin`/`direct_delete` leave nothing on disk
    to point at, so `target` is `None` for those; reconciliation then classifies on the source's
    presence/absence alone, the degenerate one-location case of the same logic).

    `apply`: source=original_path (has the action ever touched it?), target=vault_path (did the
    quarantine copy land?). `restore`: inverted — source=vault_path (still there = not yet
    restored), target=original_path (now there = restored). `purge`: source=vault_path (the
    vaulted copy being permanently deleted), no target — a purge has no destination to check.
    """
    if entry.operation == "apply":
        target = entry.vault_path if entry.method == "vault" else None
        return entry.original_path, target
    if entry.operation == "restore":
        return entry.vault_path, entry.original_path
    if entry.operation == "purge":
        return entry.vault_path, None
    return None, None  # pragma: no cover -- Literal["apply","restore","purge"] is exhaustive


def _exists(path: Path | None) -> bool:
    return path is not None and os.path.exists(long_path(path))  # noqa: PTH110 -- \\?\, not Path


def _is_contained(path: Path, container: Path) -> bool:
    """Same zip-slip-equivalent check as `executor._is_contained` (kept as a small local copy
    rather than importing a private helper across modules) — used below exactly the way
    `executor.RestoreIntegrityError`'s pre-restore check uses it: a manifest entry's own claimed
    `vault_path` is untrusted data (this tool's own append-only "archive"), so before treating it
    as ground truth for a `"completed"` classification, verify it actually resolves inside the
    configured vault directory."""
    resolved_path = path.resolve()
    resolved_container = container.resolve()
    return resolved_path == resolved_container or resolved_container in resolved_path.parents


def _classify(entry: QuarantineManifestEntry, vault_dir: Path) -> tuple[ReconciliationOutcome, str]:
    """The four-way stat-based classification ADR-0026 specifies: source-only -> aborted (the
    action never ran); target-only -> completed (it ran, only the DONE record was lost to the
    crash); both or neither -> needs_review, never guessed. For an operation/method pair with no
    real target (`recycle_bin`/`direct_delete` applies, and every purge), there is only one
    location to check, so "target absent" degenerates to source-presence alone: source present
    -> aborted, source absent -> completed — still never a guess, since that IS the only
    externally-observable fact for those cases (see `RecycleBinRestoreUnsupportedError`'s
    docstring in executor.py: this tool has never had a programmatic handle on the Recycle Bin).

    A `vault_path` that doesn't resolve inside `vault_dir` is never trusted enough to synthesize
    a `"completed"`/`"aborted"` verdict from — flagged `needs_review` unconditionally instead,
    same zip-slip-equivalent posture as `executor.RestoreIntegrityError`.
    """
    if entry.vault_path is not None and not _is_contained(entry.vault_path, vault_dir):
        return (
            "needs_review",
            f"recorded vault_path {entry.vault_path} does not resolve inside the configured "
            f"vault directory {vault_dir} — refusing to auto-classify, resolve by hand",
        )

    source, target = _source_and_target(entry)
    source_exists = _exists(source)

    if target is None:
        if source_exists:
            return "aborted", f"source {source} still present — the action never executed"
        return (
            "completed",
            f"source {source} is gone — the action completed before the crash, only the "
            "DONE record was lost",
        )

    target_exists = _exists(target)
    if source_exists and not target_exists:
        return "aborted", f"source {source} still present, target {target} was never created"
    if target_exists and not source_exists:
        return (
            "completed",
            f"source {source} is gone and target {target} exists — the action completed "
            "before the crash, only the DONE record was lost",
        )
    if source_exists and target_exists:
        return (
            "needs_review",
            f"both source {source} and target {target} exist — ambiguous (e.g. a "
            "cross-volume copy-fallback crashed after the copy but before the source was "
            "removed); resolve by hand, do not guess",
        )
    return (
        "needs_review",
        f"neither source {source} nor target {target} exists — cannot determine what "
        "happened to this item; resolve by hand, do not guess",
    )


def _resolving_entry(
    entry: QuarantineManifestEntry, outcome: ReconciliationOutcome, now_ts: float
) -> QuarantineManifestEntry:
    if outcome == "completed":
        if entry.operation == "restore":
            return entry.model_copy(
                update={"phase": "done", "restored": True, "restored_at": now_ts}
            )
        if entry.operation == "purge":
            return entry.model_copy(update={"phase": "done", "purged": True, "purged_at": now_ts})
        return entry.model_copy(update={"phase": "done"})
    if outcome == "aborted":
        return entry.model_copy(update={"phase": "aborted"})
    return entry.model_copy(update={"phase": "needs_review"})


def _scan(
    manifest_path: Path,
) -> tuple[int, int, list[QuarantineManifestEntry]]:
    """Returns (scanned_intents, already_resolved, orphaned_intent_entries)."""
    entries = read_manifest_entries(manifest_path)
    resolved_ids = _resolved_intent_ids(entries)
    intents = [e for e in entries if e.phase == "intent"]
    orphaned = [e for e in intents if e.intent_id is not None and e.intent_id not in resolved_ids]
    already_resolved = len(intents) - len(orphaned)
    return len(intents), already_resolved, orphaned


def cut_off_worktrees(
    manifest_path: Path, vault_dir: Path, now_ts: float
) -> list[QuarantineManifestEntry]:
    """Git worktrees whose folder a restore brought back without getting to the line that says so,
    as that line would read. Without this the page offered to restore them, which then refused
    because the folder is there, and nobody said that git does not work in it. Writes nothing."""
    _scanned, _resolved, orphaned = _scan(manifest_path)
    mine = [
        e
        for e in orphaned
        if e.operation == "restore" and e.category == agent_artifacts.CAT_WORKTREE
    ]
    if not mine:
        return []
    known = {
        (e.batch_id, e.original_path): e.restored
        for e in fold_latest_manifest_entries(manifest_path)
    }
    return [
        _resolving_entry(e, "completed", now_ts)
        for e in mine
        # An earlier try that was cut off says nothing once a later one has finished.
        if not known.get((e.batch_id, e.original_path))
        and _classify(e, vault_dir)[0] == "completed"
    ]


def compute_reconciliation(
    manifest_path: Path | None = None,
    vault_dir: Path | None = None,
    *,
    compare: bool = True,
    compare_only: Collection[Path] | None = None,
    progress: Callable[[str], None] | None = None,
    stat_missing: bool = False,
) -> ReconciliationReport:
    """Read-only preview: classifies every orphaned intent against real on-disk state, but
    writes nothing. Safe to call from the dashboard on every page load — pure `os.stat` reads,
    no manifest mutation, so repeated calls are side-effect-free and always reflect current
    reality (an intent one call classified `needs_review` might classify `completed` a moment
    later if the user manually finished the move by hand — this function has no memory of its
    own past calls, only `reconcile_manifest`'s writes do). Classification is purely presence/
    absence-based, so there is no `now` parameter to fake a clock for — nothing here is
    time-dependent."""
    resolved_manifest_path = manifest_path if manifest_path is not None else DEFAULT_MANIFEST_PATH
    resolved_vault_dir = vault_dir if vault_dir is not None else DEFAULT_VAULT_DIR
    scanned, already_resolved, orphaned = _scan(resolved_manifest_path)

    reconciled: list[ReconciledItem] = []
    for entry in orphaned:
        outcome, detail = _classify(entry, resolved_vault_dir)
        if entry.intent_id is None:  # unreachable: _scan only returns entries with an intent_id
            raise RuntimeError("compute_reconciliation: orphaned entry with no intent_id")
        reconciled.append(
            ReconciledItem(
                intent_id=entry.intent_id,
                operation=entry.operation,
                batch_id=entry.batch_id,
                original_path=entry.original_path,
                vault_path=entry.vault_path,
                outcome=outcome,
                detail=detail,
            )
        )
    return ReconciliationReport(
        scanned_intents=scanned,
        already_resolved=already_resolved,
        reconciled=tuple(reconciled),
        kept_copies=kept_vault_copies(
            resolved_manifest_path,
            compare=compare,
            only=compare_only,
            progress=progress,
            stat_missing=stat_missing,
        ),
    )


def reconcile_manifest(
    manifest_path: Path | None = None,
    vault_dir: Path | None = None,
    *,
    now: float | None = None,
    compare: bool = True,
    compare_only: Collection[Path] | None = None,
    progress: Callable[[str], None] | None = None,
    stat_missing: bool = False,
) -> ReconciliationReport:
    """Same classification as `compute_reconciliation`, but appends a resolving manifest entry
    (fsynced, one per orphaned intent) for every item it reconciles — `phase="done"` for a
    completed action (restoring `restored=True`/`purged=True` as appropriate so it folds back
    into normal current-state reads, see `executor.fold_latest_manifest_entries`), `"aborted"`
    for a never-executed one, `"needs_review"` for an ambiguous one. Idempotent: a second run
    finds these intents already resolved (their `intent_id` now has a matching non-intent entry)
    and reconciles nothing further for them — including `needs_review` ones, which stay flagged
    for a human rather than being re-classified automatically on every run."""
    resolved_manifest_path = manifest_path if manifest_path is not None else DEFAULT_MANIFEST_PATH
    now_ts = now if now is not None else time.time()
    preview = compute_reconciliation(
        resolved_manifest_path,
        vault_dir,
        compare=compare,
        compare_only=compare_only,
        progress=progress,
        stat_missing=stat_missing,
    )

    for item in preview.reconciled:
        logger.info(
            "recovery.item_reconciled",
            operation=item.operation,
            batch_id=item.batch_id,
            original_path=str(item.original_path),
            outcome=item.outcome,
        )

    if preview.reconciled:
        # Re-fetch the actual orphaned entries (preview only carries summary fields) to build
        # full resolving records — a second pass over the same manifest, acceptable here since
        # `reclaim recover` is an explicit, infrequent maintenance operation, not the hot path
        # `_append_and_sync`'s per-item fsync cost was measured for.
        entries = read_manifest_entries(resolved_manifest_path)
        by_intent_id = {
            e.intent_id: e for e in entries if e.phase == "intent" and e.intent_id is not None
        }
        resolving = [
            _resolving_entry(by_intent_id[item.intent_id], item.outcome, now_ts)
            for item in preview.reconciled
            if item.intent_id in by_intent_id
        ]
        append_manifest_entries(resolved_manifest_path, resolving)

    return preview
