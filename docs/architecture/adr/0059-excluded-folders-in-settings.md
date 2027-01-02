# ADR-0059: Excluded folders are managed in Settings and take effect at once

Status: accepted (1 Jan 2027). Builds on ADR-0039, ADR-0054 and ADR-0058.

## Context

A user could exclude a folder only by editing `config.toml`. That is the most important safety
setting, so the owner wants it in Settings before the beta. Two facts made a plain form unsafe:

- **The dashboard server keeps the configuration in memory.** Seen on build 22 (1 Jan 2027): the tray
  paused the weekly clean by writing `config.toml`, Settings went on showing "on", and the next click
  switched it the wrong way. An exclusion written by another process would be missed the same way.
- **A scan, a one-click clean or the weekly clean can be running** with the list it started with.

## Decision

1. **Where it is stored.** One entry per folder in `[safety] deny`, as the folder's full path with `/`
   and with `[` written as `[[]`. A `;` or `,` that would be read as the border between two entries is
   written as `[;]` or `[,]`, and a last character that is an unusual space in brackets too, so that the
   entry names that folder and nothing else. No new key: an older build, after a rollback, would ignore a key it
   does not know and the folder would silently lose its protection. Every reader of the list (scan,
   clean, apply, growth, index check, tray, assistant) already honours `deny`, including the contents,
   upper and lower case, a trailing slash, short names and where a junction leads.
2. **What may be added.** An existing folder on a local drive, written as a full path. Refused, with the
   reason: a file, a missing folder, a drive root, the Windows and Program Files folders, the user's
   profile folder itself and anything above it (they would exclude everything), a network path, text
   with `*`, `?` or control characters, and a path with a part that ends in a dot or a space (Windows
   leaves those out when it opens a path, so `foo.` would exclude or be taken for `foo`; a no-break
   space is kept by Windows and is accepted). The stored path is the folder as written; where that is really
   somewhere else, the answer shows the real place too. Adding one that is already covered changes
   nothing and says which entry covers it. Covered means by what an entry says: a folder that is
   covered only through a junction or a short name is written, because the link can be pointed
   elsewhere. And covered means where it leads as well: a junction inside an excluded folder leads to
   files that the excluded folder does not cover, so adding that junction writes it. For this the disk
   is asked about the folder that was typed, also inside an excluded one; not when the folder itself is
   on the list. A `%` is written as `[%]`, so a folder named `%TEMP%` does not also exclude what the
   variable names.
3. **What may be removed.** Only entries that name one plain folder. Names (`[exclusions]
   project_names`), patterns and `re:` entries are listed as "locked: set in config.toml" and have no
   Remove button; the server refuses them too. Removing needs a second step that names the folder and
   says that scans and cleans will look inside again. The last remaining entry cannot be removed (an
   empty list means "not loaded", ADR-0054). A folder that another entry still covers stays excluded,
   and the answer says so. When it is a junction whose target is open again, the answer names the target.
4. **At once, in this order:** leave a marker file beside the index that says its rows are still to be
   tidied; write `config.toml` (to a file beside it, then replace, so that it is never half written); take
   the new list into use (the safety rules before the new configuration is published); cancel a running
   scan, duplicate check or AI analysis of this server; drop what was computed with the old list; turn
   the index rows inside the folder into its one row with the last known size and date (rows only, the
   folder is not opened); remove the marker. Only then does the request answer. If a step after the write
   fails, the exclusion stays and the answer says what is left to do; the rows are then collapsed before
   the next scan or candidate list, never shown. A server that starts and finds the marker does the same,
   so a process that ended in between leaves nothing behind. A hand edit that adds an entry is marked in
   the same way. A marker that cannot be written does not stop the exclusion.
   **Writers:** one at a time, also across processes (a lock on `config.toml.lock`, waited for 5 s, then
   the change is refused; a lock that can never be made, for lack of rights or because a folder has
   its name, is said at once). While the file is held by another program the write waits, and looks again
   before each try: a change made meanwhile is kept and this change is made on top of it.
5. **A change made by another process counts as well.** Before each request the server compares the
   file's time and size with what it loaded and reads it again when they differ. The assistant server
   does the same. A file that cannot be read keeps the list in memory, stops a running scan, duplicate
   check or AI analysis, and refuses every scan, clean and apply until it can be read.
6. **What is already running looks at the file too.** Each clean, apply, move or scan takes, before it
   reads any pattern, the configuration and the file's signature as one pair, and looks again as it goes
   (one `stat` per look). It keeps looking after the first change: a second exclusion, or the file
   becoming unreadable, counts at once, and unreadable stays unreadable for that run. A junction on
   the list that is pointed elsewhere during the run counts as an added exclusion (since 2 Jan 2027:
   a clean went on with the list it had started with and removed files at the new target). Where
   junctions lead is looked up at most about once a second, so files can still go for that long.
   - One-click and weekly clean look before every removal and before each tool command. When an
     exclusion was added since the start, or the file can no longer be read, the clean stops there the
     way it stops at its time limit: what was removed stays counted, the rest is left for the next clean.
   - Apply (dashboard, assistant, command line): items moved to the vault or the Recycle Bin are checked
     one by one against the current list right before each move. A permanent delete stops at any added
     exclusion, and looks before every file and folder inside a folder; an item stopped half way is
     reported as partly removed, with what is gone.
   - A copy to another drive (a vault on another drive) looks before each file and last before the
     source is removed. It stops when this item is excluded or the file cannot be read: the copy is
     taken away, the source is untouched and the item counts as skipped. A copy that cannot be
     taken away (a file in it is open) is named in the answer and in the manifest as `needs_review`; it
     is not compared with the source, which is excluded now. Removal of the source,
     once begun, finishes. Restore copies back without this stop.
   - Purges, the one right after an apply and `purge`, treat the vault copy as what it is: the
     only copy. Neither starts on an item once any folder was added or the file cannot be read,
     and both look before every file and folder. A purge that ends after removing a part (a stop,
     or a file that would not go) is never recorded as purged: the manifest entry gets
     `vault_lost_entries` and `vault_lost_bytes` (manifest schema 3), and apply, `purge`, undo and
     the vault list say how much is gone and that the rest is still in the vault.
   - `purge` keeps an item that is excluded, itself or something in its copy, and purges the
     others; it says which it kept. This replaces ADR-0001's whole-run abort for the user's own
     exclusions only. Any other block still aborts the whole run.
   - The duplicate check (dashboard, assistant, `apply --include-duplicates`) looks at every
     batch and stops without a result. A growth snapshot lists no further folder, keeps only the
     drives' figures and is not marked complete.
   - Relocation, "delete old copy": looks before the comparison, during it, and before every
     removal. A stop removes nothing more. A half removed old copy stays in the journal as
     `deleting_old`, which `relocate delete-old` finishes, unless it is excluded itself.
   - A move to another drive looks between copied files and right before the source is renamed; a stop
     there rolls back and the source is untouched. Past the rename the move is finished. The answer to
     the exclusion says when a running move or delete works on that folder.
   - A scan in another process (`scan` on the command line, the assistant server) stops, says why, and
     turns the rows it wrote inside a newly excluded folder into the folder's one row before it ends.
7. **Removing an exclusion** never looks inside by itself: the one row stays until the next scan.

8. **Rows stored through a junction.** A scan of a junction stores paths through it. When its target, or a
   folder in it, is excluded later, those rows are turned into the one row as well. For this the disk
   is asked where the topmost folders of the index really are, and nothing else (since 2 Jan 2027:
   the treemap still named folders inside). A link to a network folder is refused from the link
   alone, before the server is asked.

## Consequences

- An exclusion written by hand works without a restart.
- What remains: a move past its rename finishes. Undoing a move is not watched (it only brings files
  back). A move started by the assistant server is watched, but the dashboard's answer has no note about
  it. The page has no button for an old copy left in `deleting_old`.
- Rows inside a folder that was excluded by hand while no process of this app was running stay in
  the index until the next scan. The candidate list, the duplicate review, the summary and the
  one-click summary were checked to name nothing inside them, and after a restart the treemap is
  empty until a scan. Other readers of the index were not checked.
- While an addition waits for a running scan to stop (up to 20 s), other requests wait too. An
  addition also waits for a folder-size calculation that is running (27 s in a forced test); the
  exclusion is written and in use before that wait.
- A change that puts a file of the same size and time back in place, writing into the same file,
  is not noticed until the next change or start.
- A process that is killed in the middle of a purge leaves no count of what went: crash recovery
  calls the copy not purged, and it can be a part of one.
- After a rollback to a build before this one, every exclusion holds, except one: for a folder that is
  itself a junction and has a `%` in its name, only the junction's own path is protected, not where it
  leads. That build also restores what is left of a partly purged copy without saying it is incomplete.
- A tool's own clean (npm, pip, uv) that has already started is not interrupted; those tools empty only
  their own cache folders, and a cache that is or contains an excluded folder is not started (ADR-0039).
- The list in Settings shows names of the user's folders. They stay on the PC; the beta report and the
  diagnostics still hold none.

## Who removes files, and who looks first

Every place in `src/` that deletes something, except this app's own temporary, lock and marker files,
its stored key and its approval files:

| Caller | What it removes | Looks at config.toml |
| --- | --- | --- |
| `cli._run_purge` → `purge.purge_expired` | vault copies | yes |
| `purge.purge_expired` → the two removers | vault copies | yes, per item and inside |
| `executor.apply_batch`, permanent delete | the user's files | yes, per item and inside |
| `executor.apply_batch`, purge at once | vault copy | yes, per item and inside |
| `executor._remove_source_after_copy` (a copy to another drive) | source of a proved copy | last look before it starts, then finishes; restore: no |
| `executor._atomic_move`, cleanup | our own unfinished copy | no: not the user's data |
| `executor._discard_redundant_vault_copy` | our copy, byte for byte the source | no: the source stays |
| `relocate._finish_delete` | old copy after a move | yes, before each removal |
| `relocate._remove_our_restore`, `_rebuild_restore` | our unfinished copy made by an undo | no: not the user's data |
| `relocate._discard_target` | the moved copy, once the original is back and compared | no: part of an undo |
| `executor.apply_batch`, Recycle Bin | the user's files, one item at a time | yes, right before each item |
| `regenerable`, one-click and weekly clean: files | cache and temp files | yes, last thing before each file |
| `regenerable`, one-click and weekly clean: folders and links | emptied folders; the link, not its target | yes |
| `relocate`, mirror of a second copy pass | in our copy, what the source no longer has | no: not the user's original |
| `relocate`, empty folders, our junction, streams of our copy | nothing with content of the user | no |
| `agent_artifacts._remove_tree`, after a vault move | git's admin entry of the worktree (a copy is kept in the vault) | yes, before it starts |
| `agent_artifacts`, a restore's backup, part files and placeholders | our own files | no |
| `deletion_manifest`, old run files | our own records | no |

## Alternatives

- **A new `[exclusions] folders` key:** clearer in the file, but lost after a rollback.
- **A file of its own:** two places to read, and every reader has to know both.
- **Ask the user to restart:** leaves a window in which the folder is still scanned or cleaned.

## Addendum (2027-01-02): second review of the links, the test build and the sign-in script

An independent review (rev-ex10, export of `51ad998`) with 29 planted faults and probes.

- **Fixed.** The sign-in script took any `reclaim.exe` below `$env:LOCALAPPDATA` for its own
  account's app; elevated, Windows gives the path of another account's process, and the variable
  can be set to it. Now the owner's SID must be this account's, the folder is the known folder, and
  the script refuses to run elevated. The task it starts is named after `[Environment]::UserName`,
  not `$env:USERNAME`. A link whose target is a disk of this PC mounted in a folder
  (`\\?\Volume{...}`, `GLOBALROOT`) was refused as a network folder; it is local.
- **Tests added for faults the review's file list missed.** A scan root with a row of its own, and
  an empty one, leading to an excluded folder (A7, A8); 5,000 names never give a test build a port
  below 8430 (B3). A12 (no time check between two files) is caught by 11 tests of
  `test_clean_time_limit.py`, which the review did not run.
- **Corrected, not changed.** Link lookups are repeated after at most 1 s while one costs under 1 s,
  so their share of a run can reach cost / (cost + 1 s): 44% at 0.8 s. The comment said about 5%.
  Kept on purpose: a junction on the list pointed elsewhere during a clean is protected within a
  second; a slow lookup only makes the clean slower, and the time limit stops it for the next run.
- **Known limit.** Rows stored through a junction that is pointed elsewhere before its old target is
  excluded keep their names until that folder is scanned again: the index does not record where a
  scan root led when it was scanned. Nothing is deleted there (a delete asks where the path leads
  at that moment); only names show in the index and the treemap. Recording it needs a column in
  `completed_scan_roots`, a migration: left for later.
- **Known, older, unchanged.** The sign-in script hard-codes the real app's uninstall key and
  process names; for a test build every request is refused, so it fails closed. `serve` opens the
  browser before it knows the port is free. The uninstaller ends the app by image name, after it has
  allowed the uninstall.

