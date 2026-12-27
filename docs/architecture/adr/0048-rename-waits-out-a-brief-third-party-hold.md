# ADR-0048: A folder rename waits out a brief third-party hold

Status: accepted. Scope: `reclaim.relocate` (`_rename`, the junction open) and the apply
preflight's in-use probe (`reclaim.preflight.check_file_in_use`).

## Context

On the owner's machine every full local test run failed 4-5 relocate tests (a different subset
each time) that pass in GitHub CI. Each failure was `PermissionError: [WinError 5] Access is
denied` on a *folder* rename shortly after files were written under it, surfacing as
`InUseError: ... is in use (a program has a file open under it)`.

Measured (2026-12-18, this machine, Defender real-time protection on, Windows Search running):

- Windows answers a folder rename with ERROR_ACCESS_DENIED (5), not ERROR_SHARING_VIOLATION
  (32), while any file under it is open (pinned by `tests/test_relocate_rename_hold.py`).
- The failing rename in `test_a_kill_anywhere_in_the_new_rollback_loses_nothing` was retried by a
  diagnostic wrapper: it failed with winerror 5 over a 7-file folder and succeeded on the retry
  50 ms later. Restart Manager (`RmGetList` over every file in the folder) named no holder.
- A share-mode-0 probe of a freshly written file (the executor's `file_has_open_handle`) was
  refused for 13 ms once in 48 runs of `test_refusal_manifest_hygiene.py`, again with no holder
  named, after the test's own handle was closed.

So: another program opens just-written files for a few to some tens of milliseconds and then lets
go. Restart Manager sees only registered-application handles, so the holder is not named; the
timing, the lack of any other process of ours and the machine's configuration point at the
real-time virus scanner, and an indexer would behave the same. Every Windows machine runs one, so
a user can meet the same refusal, most likely right after a program has written into the folder
being moved or probed (a build, a download, an installer).

## Decision

`_rename` retries an `OSError` whose `winerror` is 5 or 32, after 0.05, 0.1, 0.2, 0.4 and 0.8 s
(1.55 s in all), then tries once more and raises that error unchanged. Everything else is raised
at once: a missing source, an existing target, an injected or other error.

The same waits cover one more step of the same shape: `_create_junction`'s exclusive open of the
folder it has just made (a second family failure, `[WinError 32]`, seen in the second verification
run). Nothing has changed at that point but the empty folder, so opening it again is safe; a hold
that persists still fails and the existing cleanup applies. When that cleanup's `rmdir` is
refused by the same hold, the open's own error is still the one raised (the cleanup failure is
attached as a note); before, the `rmdir` error replaced it.

Why this cannot lose data: a rename either happens or changes nothing, and the OS itself checks
on every attempt that the source exists and the target does not, so a retry sees the same
preconditions a first try does. Nothing else is retried: copies, removals and journal writes keep
their existing handling.

The apply preflight's in-use probe gets the same treatment. The full verify after the relocate
fix failed one other test, `evals/test_apply_identity_reverify.py::test_entry_count_guard_downgraded_candidate_bytes_actually_freed`: the fixture it had just
written was skipped as `file_in_use` (the 13 ms hold above, on a different test). About 120
tests apply to fixtures they have just written, and a user applying right after a download or
a build meets the same skip. `check_file_in_use` therefore rechecks a held file at 0.05, 0.1,
0.15 and 0.25 s (0.55 s in all) and reports it free only if it is free from some recheck on
through the last one; held again after being free is in use. The first version took the first
free recheck as free, and the data-safety pass measured what that did to a program that opens
and closes a file in a loop (40 checks each, main / first-free / stay-free): 60 ms held and
20 ms free 29 / 12 / 28 in use, 30/30 ms 23 / 0 / 18, 200/10 ms 38 / 32 / 37. A one-off hold
is what this lets through, not a program that keeps coming back. Only a file the first
probe finds held pays the wait, and a directory's samples share one such budget, so one
candidate adds at most ~0.55 s however many of its samples are held. This changes only the early skip: the real move or delete
after it keeps its own error handling and the postcondition of ADR-0047, so a file that is
really in use still fails rather than reading as removed.

A persistent hold (a program really using the folder) still ends in the callers' `InUseError`,
after about 1.55 s more than before (the waits, then one last attempt). `_rename_back` (the
probe's way back, the one place a failure leaves a folder renamed) relies on `_rename` for a
hold and raises it after that one window; its own 5 x 0.2 s loop is kept for other errors only.
Retrying the waiting `_rename` 5 times left the folder renamed for ~8.6 s on a persistent hold
(data-safety pass) against ~0.8 s on main; it is now ~1.6 s.

## Consequences

- The relocate sweep and kill-anywhere tests, which move user data and pin the rollback and
  recovery invariants, are unchanged; they stop failing on the hold.
- An in-use probe of a folder that really is open takes ~1.6 s longer to refuse.
- `executor._atomic_move`'s `os.rename` is not changed: a refused rename there falls back to a
  verified copy-then-delete (or, for agent artifacts, a refusal), and the apply preflight skips a
  held file as `file_in_use` (now after the 0.55 s recheck); a skipped item is re-run, which is
  the safe outcome. Task 2 (postconditions on the delete path) owns that side.
- The apply preflight takes up to 0.55 s more per sampled file that is really held.
- The hygiene test fixtures wait for a just-written file to be free before applying to it; a file
  still held after 5 s fails the test with its name.

## Alternatives

- Defender exclusions for the test directories: refused by the owner, and would not help users.
- Retrying in the tests only: hides the same transient from users, and the sweeps call `_rename`
  from inside the product.
- Retrying every `OSError`: would retry injected faults the b9/b12 sweeps use to prove a single
  error is reported, and genuine permission errors.

## Addendum 2026-12-26: the window measured under load, and left as it is

A full verify under load failed one relocate test (`test_b7_..._target_drive_goes_away[False]`):
the test's own bare `os.rename` was refused with winerror 5. The product's window was then measured
on D: with freshly written trees (2,000 small files, 20 PE-looking files, 1/5/20 MB files) through
move, rollback and delete cycles, plus a 180 s loop that renames a folder straight after writing it.
Product renames are those that go through `_rename`.

| Condition | Cycles (failed) | Product renames | Held at least once | Longest hold | Refused after the window |
|---|---|---|---|---|---|
| idle | 8 (0) | 1,699 | 0 | - | 0 |
| 16 CPU burners (100% CPU) | 5 (0) | 1,130 | 1 | 66 ms | 0 |
| 16 CPU burners + disk writer | 4 (0) | 693 | 0 | - | 0 |

1 of 3,522 renames met a hold, and it was gone after 66 ms, against a window of 1.55 s. The window
is **not** widened: nothing measured comes near it, and every real in-use refusal would pay for it.
These runs did not reproduce the bare-rename failure itself (0 of 3,403 bare renames were refused),
so its cause stays an inference from the same winerror 5.

A hold that outlasts the window was forced with a real share-mode-0 handle at five points:

| Held at | Result | Data |
|---|---|---|
| the move's first probe | refused before anything is copied | source unchanged |
| the freeze, after the copy is verified | rolled back whole, and says so | source unchanged, no leftovers |
| a rollback's probe of the target | refused, the junction still works | target and old copy unchanged |
| a rollback's last rename | the junction is put back, "nothing is lost" | target and old copy unchanged |
| delete-old | stops at the held file and names it | live copy unchanged |

The same command finished in all five once the handle was closed. The second and fourth are now
tests (`tests/test_relocate_rename_hold.py`). The relocate tests' own renames go through one helper
that waits for a hold (`_rename_settled`), so a scanner cannot fail them; it is separate from
`relocate._rename`, which stays under test.

### Addendum 2026-12-27: the journal save

The journal is written to a temp file that then replaces the old one. That step did not wait for a hold.
In a full test run on 27 Dec 2026, with other test jobs keeping the CPU at 100% for half an hour, it was
refused with winerror 5 in five tests. Each move rolled back or stopped with its journal intact; no data
was lost, but the move failed for no good reason. It now uses the same waits as the renames.

### Addendum 2026-12-27: Undo

An Undo (`restore_batch`) moved each item back with one rename and no waiting. In a full test run one
rename was refused and the folder stayed in the vault. The only report was the raw Windows error, and the
dashboard did not show even that: it reloaded the list. Now:

- The move back uses the same waits. The constants and `is_hold` moved to `reclaim.rename_hold`, so
  relocate and Undo share them.
- If the folder is still held after 1.55 s, the item is left whole in the vault, the message says so,
  and the next Undo tries again. Nothing is copied in that case. Before, an item that is not an agent
  leftover was copied while a program had it open.
- One restore call waits at most 30 s in all, for items that came back after a wait as well as for those
  that did not. After that each gets one try, so a large batch behind one busy program still ends.
- "Still safe in the vault" is said only when the disk shows the item there and not at the old place.
- The dashboard lists what could not be restored, and why.

A folder that may never be written to gives the same Windows error as a held one, so it is waited for as
well, and the message names both causes. Moving items INTO the vault is unchanged: a refused rename there
means something is in use, and leaving it alone is right.
