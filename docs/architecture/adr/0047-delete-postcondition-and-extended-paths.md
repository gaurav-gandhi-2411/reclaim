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
    source is in fact still COMPLETE and byte-identical the kept copy is only an orphan duplicate
    in the vault. The first version of this addendum removed such copies on a size comparison and
    on every failure path, and a second hostile review found it could lose data. The rules now
    are:
    - **Only a copy that is KNOWN to be a copy may ever be discarded.** `_atomic_move` tags the
      exception of its copy-verify-delete fallback (`mark_vault_copy_made`) when, and only when,
      the destination was provably absent before the copy started. `apply_batch` reads that tag
      (`vault_copy_was_made`); it is never inferred from the exception type, from the vault entry
      existing, or from the source still being there. After a successful `os.rename` the vault
      entry IS the original, so the postcondition path (`_atomic_move` returned) never discards
      anything: it keeps the entry and records `needs_review`, exactly as before this addendum.
      An exception without the tag (a refused rename, a pre-existing destination, a stand-in)
      never discards either.
    - **Redundant means byte-identical, decided by content.** `fsverify.copy_is_redundant`: both
      listings are fresh and complete (`lstat` only), no reparse point on either side (the source
      root included), the same kind for every entry, every vault regular file has a file at the
      same relative path in the source with the same SHA-256 (streamed; sizes are only a fast
      reject), directories compared by structure. Any stat or read error, mismatch or doubt means
      "not redundant". A copy verified whole before the failed removal (`SourceStillPresentError`)
      is compared exactly (the source may hold no entry the copy lacks); a copy that itself failed
      midway is compared as a subset.
    - **Unknown keeps.** If the vault entry cannot be `lstat`'ed (an error other than not-found)
      it may hold the only copy of a removed file: it is kept and the manifest says
      `needs_review` with its `vault_path`, never `aborted`. `kept_vault_copies` still re-checks
      existence when listing, so it lists the entry once it is readable.
    - **Only then is the copy removed**, and the item is a plain failure (`aborted`, no
      `vault_path`). The removal stays inside the item's own vault destination, never follows a
      reparse point, and removes the batch parent only with a bare `os.rmdir`, which refuses a
      directory that still holds a sibling item's copy. The call-graph gate allows exactly that
      one primitive for `_discard_redundant_vault_copy` (a per (function, primitive) allowance,
      every other function unchanged); `shutil.rmtree`, `os.unlink`, `os.rename` there fail the
      gate itself.
    - A redundant copy that cannot be removed (a held file inside it) is kept as `needs_review`
      with a reason that says so, so `reclaim recover` lists it: no silent debris.
    `reclaim recover` / `GET /api/recovery/status` state, per kept copy and from a fresh check,
    `original_state`: `matches` (the original is still there and every vault file is
    content-identical to its counterpart, the original may hold MORE than the vault copy: the
    vault copy is the redundant one, so delete that one, never the original), or `missing` /
    `differs` / `unknown` (the vault copy may be the ONLY copy: never delete it blindly). The
    check no longer hashes on every listing: see point 15. Exit code 1 is kept for every kept
    copy and is correct: each needs a person, and `recover` never deletes anything. The restore
    path was NOT safe on the base, contrary to what this point said before the third review: if
    the original path gained an occupant after restore's pre-check and before the move, the base
    copy fallback overwrote a file (and recorded `done`) or `rmtree`d a directory. The same
    exclusive-create / `dst_is_ours` rule in `_atomic_move` now fixes both (restore refuses,
    records `aborted`, and leaves the occupant and the vault copy intact). Test:
    `test_restore_never_overwrites_an_occupant_that_appears_after_its_precheck` (file and dir,
    real rename and forced copy fallback; it fails on `4cceeda`).

    Review findings of the second hostile review, all reproduced by executed probes against the
    first version (the base passed each probe), and fixed as above:
    1. Data loss on the postcondition path: after a real same-volume rename an app recreated the
       source with the same names and sizes; the size-only check called the vault entry (the
       original) redundant and deleted it. Fixed: that path never discards, and redundancy is by
       content. Tests: `test_p1_*`, `test_a_rename_that_returns_with_the_source_back_*`.
    2. Data loss on the copy path: the source removal deleted `a.bin`, an app recreated it at the
       same size with other bytes, and the vault copy (the only copy of the original `a.bin`)
       was discarded. Fixed by the content check. Tests: `test_p2_*`.
    3. Lost record: a transient unknown of the vault entry returned "not kept", so the manifest
       said `aborted` and the only copy was never listed. Fixed: unknown keeps and records
       `needs_review`. Test: `test_p8_*`, `test_unreadable_vault_copy_is_recorded_*`.
    4. Gate widening: allowing `_discard_redundant_vault_copy` as a whole function would have let
       `os.rmdir(parent)` become `shutil.rmtree(parent)` unnoticed, wiping sibling items' vault
       copies. Fixed: per (function, primitive) allowance with its own self-tests, plus a
       behavioural sibling test. Tests: `test_gate_catches_a_widened_primitive_*`,
       `test_discarding_a_redundant_copy_never_touches_a_vaulted_sibling_*`.
    5. Surviving mutants: a junction as the source root (`tree_listing` root reparse check) and
       exact versus subset at `apply_batch` level had no test. Both now have one
       (`test_a_junction_source_root_*`, `test_exact_mode_*`, `test_subset_mode_*`).

    Second rework round (a second hostile review of the version above; probes N1a/N1b/N2/N2c/N9
    reproduced each finding, executed against the code, not read):
    6. **Alternate data streams (a regression: the base kept the vault copy).** The content hash
       reads the default data stream only, but `shutil.copy2` (CopyFile2) copies alternate data
       streams, so a vault copy can hold stream bytes the source does not (an app recreated the
       file without them) and was discarded as "identical". Rule, fail closed: an entry with ANY
       non-default stream on EITHER side, file or directory, makes the copy not redundant, and
       recovery then says `differs`, never `matches`. Streams are enumerated with
       `FindFirstStreamW`/`FindNextStreamW` on `\\?\` paths (`fsverify.stream_names`); an
       enumeration error is not redundant. Measured on this machine, not assumed: a plain file
       lists exactly `::$DATA`; a plain directory fails `FindFirstStreamW` with
       `ERROR_HANDLE_EOF` (38), which therefore means "no streams"; a stream on a directory
       lists as `:name:$DATA`; a missing entry fails with 2 (an error, so not redundant). A
       file whose only stream is the default one stays redundant when identical (e4/f5 unchanged).
       Tests: `test_n1a_*`, `test_n1b_*`, `test_n9_*`, `test_stream_names_*`,
       `test_an_alternate_stream_on_*`, `test_a_stream_enumeration_error_*`,
       `test_identical_default_stream_only_trees_are_still_redundant`.
    7. **`_atomic_move` copied onto, and cleaned up, a destination that was not absent
       (pre-existing data loss, present on the base too).** A rename can move the entry and
       still raise (a redirector reporting an error after the move); the vault entry is then the
       ORIGINAL. The fallback then either copied a recreated source over it (N2c) or failed on
       the now-missing source and `rmtree`d it in its own cleanup (N2 directory). Rules: (a)
       after the rename raised, the fallback runs only if `entry_state(dst)` is provably
       `absent`; otherwise the rename's own error is re-raised at once, with no copy, no cleanup
       and no tag, and `apply_batch` keeps the present/unknown vault entry as `needs_review`;
       (b) `dst` is then created exclusively (`os.mkdir` / `open(..., "xb")`), so "it was
       absent" and "it is ours" are one fact, and the cleanup helper removes `dst` only when that
       creation succeeded in this call (`dst_is_ours`, structural, also on the refused-rename
       path where it used to run unconditionally). Tests: `test_n2_dir_*`, `test_n2c_*`,
       `test_m12_*`, `test_a_refused_rename_never_removes_*`,
       `test_a_directory_that_appeared_at_the_destination_*`.
       Side effects, both tested: the pre-copy size/tree read is inside the cleanup scope (a
       vanished source no longer leaves the created empty destination), and
       `_discard_redundant_vault_copy` now calls the hermetic-test guard before its `os.rmdir`,
       which `tests/test_all_mutating_sites_guarded.py` required.
    8. **Surviving mutants closed.** M12 (tag/copy when the pre-copy state is "unknown") and M16
       (recovery mapping an unreadable original to `matches`) each have a test that fails if the
       mutation is made (`test_m12_*`, `test_m16_*`).
    9. **Gate.** `_settle_vault_residue` and `_discard_redundant_vault_copy` are in
       `_MUTATION_REACHING_NAMES`, so a call placed before `_preflight_skip_reason` fails the
       loop-order proof (`test_gate_catches_a_vault_discard_call_placed_before_the_preflight_guard`
       plants each call before the guard on a copy of the real source).

    **Known gate limitation, pre-existing on the base and NOT fixed here (for a later PR):** the
    call-graph gate resolves only `name(...)` and `module.attr(...)` call shapes. It does not see
    aliased imports (`from os import rmdir as r`), `getattr(os, "rmdir")(...)`, the primitives it
    does not list (`os.remove`, `os.replace`, `shutil.move`, `Path.unlink`), calls inside methods,
    `async def` functions or at module level, or a helper that wraps a primitive and is not itself
    in the reaching set. The reviewer's gate probes confirmed each on the base as well as here.
    The behavioural tests and `tests/test_all_mutating_sites_guarded.py` are the other controls on
    those shapes; the gate does not cover them.

    **Follow-ups from the third review, documented and NOT fixed here:**
    - Directory alternate data streams are dropped by the cross-volume copy fallback
      (`shutil.copytree` does not carry them). Pre-existing on the base, and the same blind spot
      as `_tree_stats` parity.
    - A cross-volume restore whose vault copy is held is recorded `aborted` although the file is
      back at its original path. Pre-existing.
    - The `failure_reason` wording "tree is still on disk" is wrong when every child was removed.

15. **Addendum: a kept copy is hashed once, listing reads fingerprints (replaces the hashing
    follow-up of the third review).** The content check of point 14 hashed every file of every
    kept copy, and of its original, on each `reclaim recover` and `GET /api/recovery/status` (the
    dashboard banner calls it on load); the reviewer measured about 4 s per GiB, and 48 s warm /
    439 s cold for a 20,000-file tree. Now:
    - **Hash once.** When `apply_batch` keeps a vault copy (`needs_review`), it fingerprints the
      vault copy and the original: per regular file the relative path, size, `mtime_ns`, file ID
      (`st_dev` volume serial + `st_ino` file index from `lstat`), the file's USN (see the
      correction below) and SHA-256, plus the keep-time alternate-stream result per side
      (`streams_clean`, informational). They go into a
      sidecar `kept-fingerprints/<intent_id>.json` next to the manifest, named by the extra field
      `fingerprint_sidecar` on the `needs_review` line, whose SHA-256 is the extra field
      `fingerprint_sha256` on the same line. The sidecar is written atomically (tmp file, fsync,
      replace) BEFORE the manifest line is appended, and a sidecar whose digest does not equal the
      line's, or whose format version is not 2, is never used. A sidecar rather than an inline field
      because a 20,000-file tree would otherwise make a multi-megabyte manifest line that every
      manifest reader parses. Like `failure_reason`, it is an extra field on that one kind of
      line (`extra="allow"`): `QUARANTINE_MANIFEST_SCHEMA_VERSION` is NOT bumped, older readers
      ignore it, and every older line (no field) keeps working.
    - **Listing trusts a stored hash only while the file is provably the same.** The rule, as
      corrected after the third review: a stored hash is reused only while size, `mtime_ns`, file
      ID (volume serial and file index) AND USN are all unchanged, and every one of them is
      available (file index and both USNs non-zero); otherwise the file is re-hashed.
      `kept_vault_copies` / `compute_reconciliation` apply it per file on both sides. Any
      mismatch, missing or malformed fingerprint, stat error, USN that cannot be read (no change
      journal, FAT/exFAT, access error, a USN of 0), a missing/unreadable/foreign sidecar (its
      recorded original and vault paths must equal the manifest line's, its name must be a bare
      file name, its digest must match) or an older line hashes the file for real. The USN is
      read only for a file whose stat already matches, so a listing opens at most one extra
      handle per file. The tree listings, the kind/size comparison and the
      alternate-stream check still run live on every listing (they read metadata, not content), so
      only the SHA-256 reads are skipped. Fail closed is unchanged: no hash valid for the current
      file means no `matches`.
    - **Explicit verify.** `reclaim recover --verify` (`verify=True` on `kept_vault_copies`,
      `compute_reconciliation`, `reconcile_manifest`) ignores every fingerprint and hashes
      everything, i.e. exactly the point 14 behaviour. The dashboard endpoint uses fingerprints
      only.
    - **Apply time.** The discard rule of point 14 is unchanged and still hashes both sides in
      full. The new keep-time pass reuses the hashes that comparison just read (`record=`), so a
      kept copy is not read a second time within one settle; a copy kept without that comparison
      (the rename and postcondition paths, an unknown state) is read once for the fingerprints.
    - **Measured** (commit that introduces this point; scratch test, pytest tmp dir, one 1.00 GiB
      kept copy of 4 x 256 MiB random files with a 1.00 GiB original, warm OS cache, this
      machine; reviewer's cold/large figures above were not re-measured): `kept_vault_copies`
      with full hashing (`verify=True`, the cost every listing paid before) 2.142 s and 2.094 s;
      with fingerprints 0.003 s on the first listing after the keep and 0.002 s on the 2nd and
      3rd. `apply_batch` including the copy and the keep-time fingerprints: 3.0 s.
    - Tests: `tests/test_kept_fingerprints.py` (no hashing on an unchanged first and second
      listing, a modified file is re-hashed and `differs`, a replaced file with a forged mtime and
      another file ID is re-hashed and `differs`, an older line and every kind of damaged sidecar
      fall back to the full comparison, `--verify` forces hashing). Mutants checked and killed:
      mtime ignored, file ID ignored, stored hash reused on mismatch, a match without any hash,
      `--verify` ignored.
    - **Correction after the third review (this was wrong in the commit that introduced point 15,
      `0495d82`, whose message cannot be changed and still says the stat triple is enough).** The
      first version reused a stored hash while `(size, mtime_ns, st_dev, st_ino)` were unchanged,
      and the "provably the same file" wording above overclaimed: on NTFS a write through a
      memory-mapped view, a handle write after `SetFileTime(-1)`, an in-place rewrite followed by
      `utime`, and a `copy2` over the file with a forged mtime change content and NONE of those
      fields, so the listing said `matches` after the original changed, and the CLI then tells the
      user to delete the vault copy (base `c688f36` said `differs` in every case; the reviewer
      reproduced all four). The fix adds the file's USN (`FSCTL_READ_FILE_USN_DATA` on a handle
      opened with `FILE_READ_ATTRIBUTES` and share-all: no content read) to the fingerprint, taken
      BEFORE the keep-time hash and re-read AFTER it together with the stat: a file that changed
      while it was hashed, or whose USN cannot be read, gets no fingerprint. The reviewer
      measured the USN moving for the memory-mapped write, the rewrite plus `utime`, and the
      `SetFileTime(-1)` write; the forged-mtime `copy2` is a write like any other and the test
      for it passes with the USN check in. This is evidence, not a proof that every possible
      write moves the USN: `reclaim recover --verify` remains the way to re-hash everything, and
      a volume with no change journal simply re-hashes on every listing (the base behaviour).
    - **Sidecar lifetime.** A sidecar is deleted when its kept copy is resolved: `reclaim recover
      --apply` removes every file in `kept-fingerprints\` that no `needs_review` line with an
      existing (or not provably absent) vault copy names, which covers a copy that was deleted,
      restored or purged and any orphan sidecar with no manifest line. It touches only a
      bare-named regular `*.json` file directly inside that directory, through the profile guard,
      and deletes nothing when the manifest is missing or unreadable. `purge` never selects a
      kept copy (it is `needs_review`, which the manifest fold excludes), so it is not a
      resolving path and does not clean sidecars.
    - **Cost, measured by the third review (F4), accepted.** Hashing at keep time is inline in
      `apply_batch` and now costs about 46-60 s for a 3,000-file kept copy, cold, against 2.4 s
      on the base (the settle comparison reads both sides, and the keep pass reuses those reads);
      a listing costs about 0.85 s against 27 s on the base. Keeps are rare (they need a held
      file). The keep-time hashing was not changed beyond what F1 needs. Reading the USN of
      every file of one side (one handle open, one ioctl, one close each), measured for this
      fix on small files, warm, median of 5 runs: 0.093 s for 1,000 files and 0.300 s for 3,000
      files (about 0.1 ms per file; plain `lstat` of the same files: 0.009 s and 0.027 s). A
      listing reads it for both sides but only for files whose stat already matches. An
      end-to-end run of the reviewer's 3,000-file probe on this branch: keep 45.7 s, listing
      1.47 s, `--verify` 4.2 s (one run, warm; scratch measurement, not a benchmark).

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
