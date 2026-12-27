# ADR-0055: The weekly clean stops itself before its time limit

Date: 2026-12-26. Status: accepted.

## Context

Task Scheduler ends the weekly clean after 45 minutes (`PT45M`), wherever it is. The run of 26 Dec 2026
took 2,437 s of those 2,700 s; the ten runs since 23 Oct had taken 337 s to 1,102 s before it. A run
that is killed can be cut off in the middle of a folder, writes no manifest footer and no audit row, and
tells the user nothing.

Where the time went on 26 Dec (from file times, about): pip and npm 2.6 min, TEMP and crash dumps
13.5 min, Chrome 15.3 min (18,068 files), uv 9.3 min.

What was measured on this machine:

- **TEMP was slow because of what stays, not what goes.** 6,258 of its 8,493 entries were small leftover
  test repositories. They are never deleted (they contain a repository), and each was read to its end
  twice on every run: once for exclusions, once for age and guards. Choosing took 242 s.
- **"The task runs at low priority after sign-in" explains part of it, not most.** Deleting 400 small
  files, normal against low priority (three runs each, medians): idle 0.74 s and 0.87 s (1.2 times),
  busy processor 0.98 s and 1.80 s (1.8 times), busy disk 1.13 s and 2.88 s (2.5 times). The run of
  15 Dec also started minutes after a boot, at the same priority, and took 337 s. The amount of work
  differed more: 62 MB then, 4.8 GB on 26 Dec.

## Decision

1. **A scheduled run has a budget of 38 minutes** and leaves 7 for the last measurement, the manifest and
   the audit log. The time is checked between two files or folders only, never inside a delete. A
   file is therefore never half deleted; a folder can be left partly emptied.
2. **A tool's own clean (`uv cache prune`, `npm cache clean`) is not started unless its whole timeout
   fits**. `uv cache prune` needs 15 minutes left (it took 9.3 on 26 Dec) and may use all that is
   left; its wait for the lock is shortened to fit. If it is still running at the limit it is
   ended and reported as stopped, not as a busy lock.
3. **An item that was cut off or never started has the status `stopped_time_limit`.** What it removed
   until then is counted. The manifest footer lists every item with its status, the audit log adds each
   item's duration, and the toast and the weekly digest say that the run stopped at the time limit.
4. **What is left is finished at the next sign-in, once.** If that run reaches the limit too, the rest
   waits for the next weekly run: a slow machine must not clean for 38 minutes after every sign-in.
   The one folder that was being emptied is not part of that: our own deletes make it look
   changed today, so the age rule keeps the rest of it for at least another week.
5. **The TEMP step reads less.** It looks at the first 16 folders of an entry, nearest first, and leaves
   the entry when a repository, virtualenv or `node_modules` is there. Exclusions are matched first, on
   names, before a folder is listed. The full check stops at the first file that is too young, because
   one is enough to keep the entry.

Runs started from the dashboard, dry runs and `auto-clean --apply` without `--scheduled` have no limit.

## Evidence that the same things are deleted

- Real machine, dry run, exclusions loaded, 8,493 entries: the old and the new rule chose the same 71
  entries with the same sizes. Choosing took 242 s before, and 23 s and 29 s in two runs after.
- 25 generated folder trees with a mix of ages, repositories, links and excluded names: what was
  actually deleted equals what the old rule chose.

## What the independent review found (2026-12-27)

The first version of this change had six faults that its own tests did not show. Five are fixed and
the first is now documented behaviour; each has a test:

- A folder cut by the limit looks new to the retry, so the retry leaves it. The first fix put the
  old dates back. **A second review showed that this could delete a user's file**: a file copied in
  during the run keeps its own old date, and the folder's date was the only sign of it. The dates
  are no longer put back; the rest of that one folder waits. The first tests could not show any of
  this, because they pretended it was 2033.
- uv was given 300 s for a prune that needs about 560 s, could be ended in the middle, and was then
  reported as waiting for a lock.
- A tool's timeout did not end the wait while the tool's child kept the output open (`npm.cmd` has
  this shape: 8.4 s for a timeout of 1 s). Output now goes to files. The child is not ended.
- An item left for later whose category was then switched off asked for a retry at every sign-in.
- Measuring a cache after its tool ran had no limit; it now has two minutes past it.
- A pytest folder cut by the limit was described as "in use by a process".

In 150 random trees (28,350 entries) the new code never deleted anything the old code would not
have, and the manifest matched the disk.

## Consequences

- An entry that holds both a repository near the top and an excluded name further down is now reported
  as "contains a repository" instead of "excluded". It is left alone either way. An entry with a
  repository that is also younger than a week is now listed as left for review; before, it was not
  mentioned.
- One folder walk or one file delete can overrun the 38 minutes; the 7 minutes are for that.
- Not measured yet: a real scheduled run with this change. Only choosing in TEMP is known to be faster;
  the Chrome and uv steps do the same work as before, and are now cut off cleanly if they take too long.
- Stopping at the first young entry on its own saved little (214 s to 203 s). Looking only at an entry's
  own names saved nothing: the repositories sit one folder down.

## Alternatives

- **Raise the task's limit.** Rejected: a killed run would still say nothing; it would only be rarer.
- **Delete the leftover repositories.** Rejected: the clean must never delete a repository on a guess.
- **Run at normal priority.** Rejected for now: it would compete with the user right after sign-in, and
  the gain is at most the factors above.
