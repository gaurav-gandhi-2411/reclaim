# ADR-0047: Delete postcondition and extended-length paths

Status: accepted (P1 data-safety fix, 17 Dec 2026).

## Context

The owner reported items shown as "cleaned" while files stayed on disk: files whose names end in a
dot or a space, and files on paths longer than 260 characters. This machine has
`LongPathsEnabled=0`. Reproduced against `origin/main` 18ff8c0 with a hermetic fixture
(`temp` root holding `dot.`, `space `, `dotdir./inner.bin`, a 14-level tree past MAX_PATH and one
plain `other.bin`): the regenerable tier removed only `other.bin`, reported the item `cleaned`
with 1,000 bytes, and left every other entry on disk.

Mechanism. Win32 normalises a path before use: `foo.` and `foo ` lose their last character
(`GetFullPathNameW`, which `os.path.abspath` and a plain `os.stat`/`os.unlink` go through), so the
call hits `foo`, a different entry or none; past MAX_PATH the call fails outright. The regenerable
tier then read `FileNotFoundError` as "already gone" (`_changed_since_plan`, `_delete_one_file`),
`file_has_open_handle` probed the stripped name and answered "not in use", an unlistable
over-length subtree was skipped by `except OSError: continue`, and the item was `cleaned` as soon
as any other file in it was removed. It could also act on the WRONG entry: a plain-path unlink of
`foo.` deletes a sibling named `foo`. The executor's `apply_batch` already used `\\?\` paths and
had a K2a postcondition (ADR-0036 follow-up), but its existence check failed open on any error
other than not-found, a copy-based vault move never proved its source was gone, and a synchronous
or scheduled purge was counted as purged and freed without checking the vault copy.

## Decision

1. **One helper, `reclaim.fsverify`.** `to_extended(path)` returns the absolute `\\?\` form (UNC:
   `\\?\UNC\`), keeps the exact last component (no `abspath`), is idempotent and delegates to
   `scanner.long_path`. `to_display` strips the prefix for logs, results and manifests (the
   plain path is what the owner sees and what existing readers expect).
   `entry_state`/`still_present` do an `lstat` (never following a link) on the extended path:
   "absent" only on a definitive not-found, anything else is "unknown" and counts as PRESENT
   (fail closed).
2. **Delete and verify through the extended path at every destructive choke point:**
   `executor` (`unlink_clear_readonly`, `rmtree_reparse_point_safe`, `_atomic_move`, apply,
   synchronous purge), `regenerable` (`_delete_one_file`, `_delete_tree_contents`,
   `_remove_reparse_entry`, the scan/size/open-handle walks and the pytest-temp check) and
   `purge`. Safety checks keep their semantics; the guards in `reclaim.safety_env` and the
   exclusion matching still see the same logical path (the `\\?\` prefix is mapped back to the
   drive path before any profile-root comparison, and the exclusion check for a name ending in a
   dot, which used a plain lstat that reported "missing", now looks at the exact name).
3. **Postcondition.** After each delete (and each directory removal) the entry is `lstat`ed. Still
   present (or unknowable) means FAILED with `still_present_after_delete`: no bytes counted, no
   `deleted` manifest line, item not `cleaned`.
   - Regenerable: `RegenerableItemResult.entries_failed`/`failed_paths`; status `failed` (nothing
     removed) or `partial` (something removed and something left); an empty directory that will
     not go and an unlistable directory count too. Surfaced in the audit row, the API response
     (`entries_failed`), the CLI (`still_on_disk:` lines) and the dashboard.
   - Executor/purge: the existing item results (`succeeded=False`, `error` starting with
     `still_present_after_delete`); the quarantine manifest closes the intent as `aborted` with an
     extra `failure_reason`, never `done`.
4. **Vault move whose source is still present** (an antivirus holding it, a copy-then-delete
   fallback whose delete failed or silently did nothing, a move that copied but did not remove).
   The vault copy is never lost and is never rolled back (the source may be the only complete
   copy in a partial-delete case). The item FAILS, the result carries the vault path, and the
   manifest line is `phase="needs_review"` with `failure_reason` (an existing phase that
   `reclaim recover` already reports; `fold_latest_manifest_entries` ignores it, so the item can
   never read as quarantined). A move that left the source and produced no vault copy is
   `aborted`.
5. **Deletion manifest (#255) stays backward compatible.** A still-present entry is written as its
   own line kind `{"kind": "failed", "entry_kind": "file"|"dir", "path", "rule", "reason"[,
   "size", "mtime"]}` (never `file`/`dir`/`tool`), and the footer gains `entries_failed`. Existing
   fields and meanings are unchanged; a reader that ignores unknown kinds and fields still sums
   exactly the entries that were removed.

6. **The Recycle Bin gate (review finding F1).** `send2trash` accepts only a plain path, which
   Win32 normalises: with `foo` and `foo.` both on disk, recycling `foo.` would recycle `foo`.
   Before every `send2trash` call, `_require_recycle_safe_path` `lstat`s the plain string and the
   `\\?\` form and requires equal, non-zero `(st_dev, st_ino)`, and a plain path of at most 259
   characters. A plain path that is missing, unreadable, too long or a different entry fails the
   item with `recycle_bin_unsupported_path` ("use the vault method instead"), before anything is
   touched; the manifest closes the intent as `aborted`. This is the only `send2trash` call site.
7. **Polarity of the two existence questions (review finding F2).** "Is the thing I deleted gone"
   is answered by `still_present` (fail closed: gone only on a definitive not-found). "Does the
   copy I must not lose exist" is answered by `definitely_exists` (only a definitive positive
   `lstat`). Using the first for the second made an unreadable vault entry pass the postcondition;
   every vault-copy check now uses `definitely_exists`.
8. **Kept vault copies.** When a copy-based move leaves the source in place, the vault copy is
   kept and the intent closes as `needs_review` with `vault_path` and `failure_reason`. Restore and
   purge read only `done` entries, so these copies are never restored or auto-purged: they need a
   person. `reclaim recover` (dry-run and `--apply`) lists each as `KEPT_VAULT_COPY` with its
   vault path and reason and exits 1. If the source removal raised but the source is provably
   gone after the verified copy, the move completed and is recorded `done` with its `vault_path`.

9. **Attempted-and-refused is FAILED, not skipped (round 3, N1).** Only the pre-delete handle
   probe (nothing attempted) and the ADR-0036 changed-since-plan re-stat are skips. An `unlink`
   or link removal that raised and left the entry present is recorded through `_record_failed`
   with the OS error (winerror, else errno) in the reason and counted in `entries_failed`, so the
   item reads `partial`/`failed`, never `cleaned`. The executor and purge already treated a
   raised delete as a failed item.
10. **Dot segments (round 3, N2).** `to_extended` collapses `.` and `..` lexically, per segment,
    before adding the prefix (`\\?\` takes `..` literally; `abspath` would strip a trailing
    dot/space, `ntpath.normpath` keeps it but silently clamps a `..` above the root). A `..`
    above the root raises `PathEscapesRootError` (an `OSError`, fail closed). An already
    prefixed path is returned unchanged.
11. **Surfacing kept copies (round 3, N3).** `GET /api/recovery/status` returns `kept_copies`
    and sets `has_needs_review` when any exist; the recovery banner in the dashboard shows an
    extra sentence for them. The Recycle Bin length limit is 259 plain characters (MAX_PATH
    minus the NUL), tested at exactly 259 and 260.

12. **A junctioned root is skipped whole (round 4, S1; bug present on main).** A browser `Cache`
    directory (or any root a tier empties) that is itself a junction or symlink was passed to
    `_delete_tree_contents`; `scandir` follows it, so the contents of the junction's TARGET were
    deleted (a user who moved a cache to another drive lost whatever sat there). Now every tier
    refuses such a root before listing it: browser caches (`_run_browser`), temp and crash roots
    (`_aged_children`) and the pytest-temp root (already did). Decision: skip the whole root and
    report `skipped_not_present` with `refused_reparse_root: ... not followed` in the item detail
    (never `nothing_to_clean`, which would read as "looked and found nothing"); skipping is safe
    because the user can still clean the real target by hand. `_delete_tree_contents` also checks
    its own top and records a failed entry as a backstop, so a future tier cannot reintroduce it.
    A junction as a CHILD of a root is unchanged: the link entry is removed, its target never
    touched. Dry-run sizes are not measured through a junctioned cache either.
13. **Hardlink twins and the Recycle Bin (round 4, S2).** With `foo.` and `foo` hardlinked the
    `(st_dev, st_ino)` comparison passes yet Win32 recycles the `foo` name. The gate now also
    refuses any name ending in a dot or space, so those items always go through the vault.
14. **Addendum: a failed vault move leaves no orphan copy (supersedes the keep-always rule of
    point 8).** Point 8 kept the vault copy whenever the source was still on disk. A data-safety
    review (scenarios e4 and f5: a held file stops the late source removal) showed that when the
    source is in fact still COMPLETE the kept copy is only an orphan duplicate in the vault. After
    any failed vault move, `apply_batch` now settles whatever sits at the item's own vault path
    (`_settle_vault_residue`) from two fresh listings (`fsverify.copy_is_redundant`: same relative
    paths, kinds and sizes; `lstat` only, a reparse point on either side is never followed and
    means "not redundant"):
    - source complete -> the vault copy is removed (extended paths, read-only clearing, nothing
      outside the item's own vault destination) and the item is a plain failure: `aborted`, no
      `vault_path`, nothing moved;
    - source partly removed, or anything unreadable or different -> the copy is kept and the item
      stays `needs_review` (the copy may hold the only bytes of the removed files); fail closed
      toward keeping data. A copy that itself failed midway (cleanup of a partial copy failed) is
      checked as a subset of the source instead of for equality;
    - the redundant copy cannot be removed (a held file inside it) -> `needs_review` with the kept
      `vault_path` and a reason that says the copy is redundant and must be deleted by hand, so
      `reclaim recover` lists it: no silent debris.
    The same settling runs on the postcondition path (`_atomic_move` returned but the source is
    still there). A vault entry that cannot be `lstat`'ed at all is still not claimed as a kept
    copy (point 7); nothing is deleted in that case either.
    `reclaim recover` / `GET /api/recovery/status` now state, per kept copy and from a fresh check,
    `original_state`: `matches` (the original is still there and holds everything the vault copy
    holds: two copies, compare and delete one), or `missing` / `differs` / `unknown` (the vault copy may be the ONLY
    copy: never delete it blindly). Exit code 1 is kept for every kept copy, and is correct: each
    needs a person, and `recover` never deletes anything. With this change a copy that only
    duplicates a complete original no longer appears at all, so exit 1 now fires only for
    genuine needs-a-person states. The restore path is unchanged (it never discards a destination).

## Consequences

- Open, not changed here (F4 and F5 stay open and are untouched by the addendum above): a deletion
  that is only delete-pending (a handle still open) can read as failed (F4), and auto-clean's exit
  code does not yet reflect `partial`/`failed` (F5).
- A run that leaves anything behind says so (`partial`/`failed`, counts, paths, reasons) instead of
  `cleaned`; `bytes_removed` counts only verified removals. A pre-existing item that used to read
  `cleaned` with a silently unreadable subtree now reads `partial`/`failed`.
- Deep trees under temp/crash/browser roots are now walked and deleted (they were silently
  skipped). Their age rule is unchanged: `_scan_tree` and the per-file ADR-0036 re-stat now see
  them too, so a fresh file deep in a tree still protects the whole top-level entry.
- Cost: one extra `lstat` per deleted file/directory (measured nowhere here; the executor's per-item
  fsync dominates `apply_batch`, the regenerable tier already stat'ed each file twice).
- Not changed, on purpose: `relocate.py` (its own journal verifies `_gone` before reporting a
  delete and uses `long_path`), the manifest `rotate` (own regular files, ASCII names), the
  scratch-index and settings-file unlinks (not user data). A direct file-handle (`CreateFile`)
  based delete (FILE_FLAG_DELETE_ON_CLOSE) was considered and rejected: the extended-path
  `os.unlink` already addresses the exact name, and the postcondition catches the rest.
- Test evidence: `tests/test_delete_postcondition.py` (real fixtures; held handles; silent no-op
  deletes) with 16 mutants, each killed (see the PR body for the table).

## Alternatives

- Enable `LongPathsEnabled` or a `longPathAware` manifest: does not fix trailing dot/space and
  cannot be assumed on the user's machine.
- Verify only in the executor (K2a already did): leaves the regenerable and purge tiers, which are
  the paths that ran unattended, counting success without proof.
- Treat a still-present vault source as success because the vault copy exists: the item would be
  quarantined in the manifest while the user's file is still in place and the space not freed.
