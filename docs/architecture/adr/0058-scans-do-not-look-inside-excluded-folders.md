# ADR-0058: Scans do not look inside excluded folders

- Status: accepted (owner decision, 27 Dec 2026)
- Builds on: ADR-0039 (exclusions), ADR-0042 (one-row folders), ADR-0054 (fail closed)

## Context

Excluded folders were protected from every deletion, but a scan still walked them and stored every
file name and size in the index. The owner decided that a scan must not look inside them: one row
per excluded folder.

## Decision

1. The scan decides from the path text, before it reads anything about the folder. An excluded
   folder gets one row, built from its parent's listing. It is not listed or searched for a git
   repository, and nothing in it is opened or stat-ed.
2. **Its size is the last one known, with the date it was measured.** Measuring again would mean
   listing the folder, which is what the decision forbids. The date is that of the last completed
   scan that covered the folder, or of its newest change when part of it could not be read. A folder that was never measured counts
   as 0 and is reported as never measured, not as empty.
3. "Excluded" means the whole exclusion list: `[exclusions] project_names` and `[safety] deny`.
   The growth snapshot already used that definition.
4. Rows an older build left inside an excluded folder are replaced by its one row, with the same
   totals, at the start of the next scan. `reclaim index-prune --excluded` does the same without a
   scan. Both read the database only.
5. Scanning an excluded folder, or a folder inside one, is refused, directly or through a junction,
   and so is counting its files for the progress estimate. A root such as `.` or `C:` is turned
   into a full path first. Below a root that is a junction or a `subst` drive, every folder is
   matched by its real path as well as by the path as typed. A folder of this PC under a network
   name (`\\localhost\C$\...`) is refused when the exclusion list holds folder paths, because they
   cannot be recognised there.
6. A dependency tree (`node_modules`, ...) that contains an excluded folder is not measured as one
   tree. It is walked the ordinary way and the excluded folder in it gets its row. Nothing inside a
   dependency tree is ever offered on its own, neither by a rule nor as a duplicate nor by the AI
   analysis, and a file in it is never the kept copy. Before that rule, walking the tree made its
   files offerable one by one: an installed package lost its `dist` folder in a test. The same was
   already possible for a tree with an unreadable file in it. This goes by the folder's name, so a
   real project kept below a folder called `venv` gets no suggestions either.
7. A junction that leads into an excluded folder counts as a match in the check before a deletion.
   That check used to follow it.

8. A folder that was taken off the list is not offered until it has been scanned again. Its row has
   no file identity, so a change since the scan could not be noticed.

## Consequences

- The logical total stays exactly the same when old rows are replaced. The physical total can grow
  slightly, because a file hard-linked both inside and outside the folder is then counted twice.
- A renamed excluded folder is a new folder: it starts as never measured. So does the rest of a
  folder that was taken off the list, had only a sub-folder scanned, and was put back.
- A `re:` pattern that only matches paths *below* a folder does not exclude the folder itself, so
  the names directly in it are still recorded.
- An exclusion written through a junction covers the folder it leads to (addendum below).
- Another computer's network folder is matched by its network path only. An exclusion written with
  a drive letter does not reach it, so use a name.
- A folder typed in a different letter case than before leaves its old inside rows in place until
  the usual spelling is scanned or `index-prune --excluded` runs.
- Disk totals still add up, but growth inside an excluded folder now shows as "unaccounted for" on
  its drive, and the "Excluded projects" growth line stays flat. The dashboard says how old the
  sizes are.
- `[safety] deny` patterns that match a large folder also hide its contents from the dashboard.
- Going back to an older build and scanning with it writes the inside rows again.
- Each scan reads every path in its part of the index once more to find such rows.

## Alternatives

- **Sum the sizes and store no names.** Keeps the total fresh, but lists every folder inside. It
  is a small change (call `aggregate_tree` for the row) if fresh totals matter more later.
- **Derive the total from the drive's used space.** Rejected: the remainder also holds unreadable
  system folders, so it would blame the excluded projects for unrelated growth.

## Addendum, 27 December 2026: exclusions and junctions, both ways

An exclusion written as a folder path now covers the folder, not only that spelling of it.

- **The list.** Every entry that starts at a place on a local drive is followed by the real location
  of that place: through a junction, a symlink, a `subst` drive or a short name. For `C:/work*` that
  includes where `C:/work` itself leads. Entries are only ever added. Before this, a file in the
  target was not protected at all, because a candidate is compared by its real path.
- **When.** At the start of every scan, clean and snapshot, and at every check of a file before it
  is offered or deleted. A junction made after the program started counts. The check per file keeps
  the answer for 20 times as long as the lookup took, normally at most one second. A lookup that
  itself takes longer than a second (a link to a dead server) is repeated less often.
- **Files, as written.** A file is matched by its path as written and by its real path. It was
  matched by the real path only, so a file reached through a junction with an excluded name was
  still offered, and could be moved to the vault (found in review; in every earlier build).
- **The folders.** Temp folders, tool caches, browser caches, growth roots and stored index rows are
  also matched by where they really are. The path as written is always matched first. For index rows
  the lookup goes down from the drive and stops at the first excluded folder.
- **Growth.** A folder stored through a junction before its target was excluded is not named any more:
  it counts in "Excluded projects".
- **Browser and tool caches.** A cache with anything excluded in it, by place or by name, is kept
  whole; only the cache folder itself was checked before. So is a cache with a folder that cannot be
  read, and the result says so. The price is one more walk through each cache: 23 s for
  the uv, pip and npm caches of one PC (40,000 folders).
- **Links.** A junction that an exclusion is written through is not removed, nor is a folder that
  holds one, also when the link leads to another link or its target is away. Removing it would end
  the exclusion. A folder that holds a junction to a folder *above* an excluded place is left alone
  too: a move to another drive would have copied what is behind it.
- **The vault.** Before a folder in the vault is deleted for good, what is in it is checked against
  today's list, under its old path, as recorded and as it really is now. Where the vault itself lies
  plays no part, nor does what is in a folder at the old path today. Links in the copy are matched by name and
  not gone through: only the link goes. Before, only the old path of the folder itself was checked, so
  something in it that was excluded later was lost. As with every other refusal, that purge deletes
  nothing. A copy that cannot be read completely is kept and reported as failed, and the others go.
- **The old copy after a relocation** is checked the same way before it is deleted. Before, something
  excluded that was only left in the old copy could go, after a confirmation that files are missing.
- **The assistant's model search** no longer enters an excluded folder through a junction.
- **What it touches.** Finding where an entry leads opens that folder to ask for its path. Nothing in
  it is listed or read. Entries that are only a name (`project_names`) are never looked up.

Limits that remain:

- An entry without a place (`*/work/*`, a name, a `re:` pattern) says nothing about where a junction
  of that name leads. Its target is covered when reached by that name, not by its own path. The same
  goes for a wildcard in the middle (`C:/w?rk/*`, `C:/*/work/*`): only what stands before the first
  wildcard is looked up.
- A junction inside an excluded folder: its target is covered when reached through that folder, not
  by its own path.
- As before, an entry without `/*` (`C:/work`) names the folder as a whole. A single file or folder
  in it is matched only by `C:/work/*`.
- A batch, and all caches of a browser, are checked once, just before the first deletion. Something
  excluded that appears during the deletions is not seen.
- A file that went to the vault through a junction which has been removed since is known only by its
  old path. An exclusion of the target does not keep it there.
- A move to a vault on another drive stores what is behind a link as ordinary files, known only by
  their old path. An exclusion of the real place, added later, keeps that place but not the copy.
- The list is read when the app starts. A new entry in `config.toml` needs a restart.
- A junction to a whole drive makes the entry cover that drive.
- An entry on a mapped network drive is not looked up, because a server that is gone can take a
  minute. A link on a local drive that leads to one is.
- Index rows stored through a junction before its target was excluded stay in the index until the
  junction is scanned again. They are not listed, hashed or offered. The check of a candidate asks
  Windows once for its real path, also for one of these.
- An exclusion written through a junction whose target changes gets a new "Excluded projects" growth
  series, as for any change of the list.
