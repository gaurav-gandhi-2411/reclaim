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
- The check before a deletion can still list an excluded folder through a junction that leads to a
  folder *above* it, when the exclusion is written as a path. It did so before, too. Nothing is
  deleted there: deleting a junction leaves its target alone.
- An exclusion written through a junction does not cover the folder when a scan reaches it by its
  real path. Write the real path, or use a name.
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
