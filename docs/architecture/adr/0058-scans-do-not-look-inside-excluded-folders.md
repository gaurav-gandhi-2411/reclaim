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
   listing the folder, which is what the decision forbids. A folder that was never measured counts
   as 0 and is reported as never measured, not as empty.
3. "Excluded" means the whole exclusion list: `[exclusions] project_names` and `[safety] deny`.
   The growth snapshot already used that definition.
4. Rows an older build left inside an excluded folder are replaced by its one row, with the same
   totals, at the start of the next scan. `reclaim index-prune --excluded` does the same without a
   scan. Both read the database only.
5. Scanning an excluded folder directly, or through a junction, is refused.
6. A dependency tree (`node_modules`, ...) that contains an excluded folder is not measured as one
   tree. It is walked the ordinary way and the excluded folder in it gets its row.

## Consequences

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
