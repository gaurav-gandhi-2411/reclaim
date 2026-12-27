# ADR-0046: Disk growth attribution

Status: accepted (pass 1: module, store, CLI; API, dashboard panel and toast follow in pass 2).
Spec: `docs/specs/disk-growth-attribution.md`.

## Context

When a drive fills, finding what grew took hours of manual folder sizing (another session's
scratch at 81.5 GiB, a 58.5 GiB overnight drop, the pagefile moving between drives). Reclaim only
knew the 80% threshold, not the cause. A full index scan takes 7-80 min, the USN journal needs
admin, and per-process write counters do not measure growth.

## Decision

`reclaim.growth` takes a **budgeted, stalest-first folder-size snapshot** (default 120 s wall,
3M listed entries, one budget shared by all roots) of volumes, root system files, known caches,
top-level folders, agent scratch sessions and (from the index, no IO) opaque dependency trees,
and stores it in `data/growth.sqlite3`. Analysis is pure functions over the stored series:

- window growth = latest complete value minus latest complete value at or before the window
  start; a `partial` (budget-cut) value is a lower bound and never an endpoint;
- the volume delta is shown with the non-nested attributed sum and a "not attributed" remainder;
- the anomaly rule is spec §1.5 (abs floor 5 GiB, share floor 2%, robust z >= 4 against the
  key's previous 14 days, ε = 0.1 GiB/day; volume-level rule over 24/72 h). Attribution drills
  down from an ancestor to a descendant that explains >= 60% of its growth, so the toast names
  `%TEMP%\claude\<project>\<session>` and not the profile.

Safety: read-only (listing only, no file is opened), reparse points are never followed or counted,
cloud placeholders are skipped, and excluded paths are matched by name before any listing, so
they are never walked or named; they appear only as one "Excluded projects" aggregate from the
index (unknown, stored as partial, when no index is given).

Deviations from the spec text: `sizes` has an extra nullable `observed_at` (index-sourced rows
are as old as the last index scan); no secondary index on `sizes` (the primary key already
serves the only access path).

## Consequences

- Growth inside a root the budget never finishes stays "partial" and invisible; it shows up as
  "not attributed". A single huge top-level folder (e.g. `AppData`) can stay partial for many
  snapshots. Nested roots are memoised so a cache inside a top-level folder is listed once.
- Unreadable subtrees count 0 in every sample (growth there is "not attributed").
- Sizes are logical bytes (not allocation size); hardlinks and NTFS compression are not modelled.
- Measured store size for a simulated year (250 keys, 6 snapshots/day, 547,500 rows, 30% of
  folders change per snapshot): 11.6 MB. This is under the spec's BELIEVED 15 MB but **above its
  5 MB success metric**; reaching 5 MB needs storing only changed values (forward-fill on read).
- Per-week precision/recall claims need >= 4 weeks of continuous snapshots; the existing logs
  are fragments (see the eval, still to do), so no such claims are made here.

## Alternatives

Diffing successive index scans (too rare, cannot explain an overnight drop); USN journal
(needs admin); per-process write counters (writes are not growth, no folder attribution).

## Addendum 2026-11-02: the anomaly toast is opt-in

Owner decision for release 1.4.0: the growth-anomaly toast is **off by default on every
machine** (`[growth] alert_enabled = false`) and is switched on from Settings ("Disk growth
alert"). Snapshot collection (`[growth] enabled = true`) is unchanged, so real history keeps
accruing for the "What changed" view and for evaluating the alert. The toggle is the explicit
opt-in, so the toast no longer also requires `[notifications] enabled` (the separate low disk
space alert); the snooze and the toast's own debounce still apply. The Settings text states the
known limits of the rule as shipped: steady growth of about 1.7 GB a day or more, or one big
copy, triggers it and can keep it alerting; growth slower than that never triggers it (the 80%
alert is the backstop); and a very noisy drive can alert on noise.

Update (#244, the volume baseline): the volume rule now alerts only on growth in excess of the
volume's usual daily rate (the median of its day-to-day rates over the previous 14 days, times
the window length), so the Settings text states these limits instead (measured in
`reports/growth_eval.md`): growth at the usual pace does not trigger it; one big copy or bursts
every 3 to 7 days still do; a sustained leak alerts for about 10 days (10.3 days for a
10 GiB/day leak) and then goes quiet; for about a week after a busy period a surge of up to the
usual rate plus 5 GiB is hidden; with fewer than 6 daily intervals of history the floor alone
applies, so a fresh install still alerts on steady growth of about 1.7 GB a day or more; and a
very noisy drive can still alert on noise. The 80% notification remains the backstop.

Revisit trigger: around early December 2026, with about 4 weeks of real snapshot history,
measure precision, recall and the false-alarm rate against the logged events. Only then
propose default-on; until then the default stays off.

## Addendum 2026-12-27: a busy PC must not lose the snapshot

On 27 Dec 2026 the 12:30 snapshot was stopped by Windows at its 15-minute limit and had saved nothing.

**Cause.** The 120-second budget covered the folder walk only. The list of dependency folders came
from the scan index with a query that read every row under the profile (1.9 million), without a time
limit, and the store was written once, at the very end. Measured on that index: 3 s with the file
cached, 33 to 40 s uncached on a quiet PC, and still running after 172 s uncached with six processes
writing small files to the same drive. During the lost run a full test suite, more tests and a build
of test copies ran on that drive. That this query was what the lost run was in is an inference: it is
the only step without a limit, but the run left no record.

**Decision.**

1. The snapshot is saved as it goes along: the drives' used and total bytes first, then the folders
   (after a folder is done, when the last save is 20 seconds old), then the rest. A run that is killed
   leaves an incomplete snapshot. A folder that was being measured is lost, however large it is. An
   early save that fails because another program holds the file is skipped; the last one waits 30
   seconds.
2. `snapshots.stopped` says in words what is missing. While the snapshot is being taken it names the
   step in progress, so a killed run has already said where it was. If only the last
   save fails, the text of the save before it stays: it names the step, not a fault. An older build ignores the column.
   No page shows it yet.
3. The index step may take 240 seconds, then the query is interrupted and the snapshot goes on without
   the dependency folders. The run is reported as "partial" in the task health line.
4. A partial index over the dependency folders alone answers the query in 0.03 s, uncached. Building it
   took 15 s, once, on a copy of that index (uncached). It is built when the app first opens the index.
   If it cannot be built (a full disk, a read-only file, another program writing), the app works without
   it and tries again at the next opening. Until then a snapshot uses the slow query, with the 240-second
   limit.
5. A run killed in the middle of a save leaves a journal, and a read-only connection cannot undo it (21 of
   60 processes killed in a loop that did nothing but save). The next time the app's own store class opens
   the file it is undone, which puts the file back to the last finished save. The tray reads the file by
   itself and shows no growth until then.
6. The walk may take at most 8 minutes, whatever `budget_seconds` says.

**What a reader may rely on.** `sizes.partial = 0` means that the figure was measured to its end,
whatever the snapshot lacks. As before, a subfolder that may not be read counts as 0 in it, and the
figures from the index are as old as the last scan. The drive figures are exact in every snapshot, and they are all the forecast reads. A new folder
is only inferred from snapshots with `complete = 1`, so a cut-off one never makes a folder look new.
`complete = 0` alone is ordinary: a large profile uses up the walk budget in every run.

**Not covered.** One call into Windows that never returns (a dying disk) still ends at the 15-minute
limit, now with what was saved before it. If it is the very first one, the question how full the drives
are, that is nothing.
