# ADR-0060: The growth view compares each folder over the period it was measured

Status: accepted (1 Jan 2027, points 3 and 4 reworked 2 Jan after a review). Changes the view of
ADR-0046. The alert keeps its rules and its moments; its text can name parts. The forecast is untouched.

## Context

On 1 Jan 2027 the owner's C: had filled by 14 GiB in a day and "What changed" named nothing.
Measured on that PC (build 22, read-only):

- A snapshot may walk for 120 s, every 4 hours. One full round over all folders takes 876 s, without
  the development scratch folder. A folder gets a full measurement every 40 h (median; p90 44 h).
- The view wants a measurement at most 6 h old and another 24 to 30 h old. 0 of 1,515 folders had both.
- Six containers (`C:\Users`, `AppData`, the projects folder, `Temp`, `C:\Windows`, a data folder)
  never finished in 120 s. Every try used up the rest of its snapshot and was stored as a lower bound,
  which no figure may use.
- Comparing each folder over its own period (end at most 48 h old, period at most 72 h) gives 1,423
  folders, 9.3 GiB of growth on C:, and the right names at the top. Strictly within one day: none.

## Decision

1. **The view states the period.** A folder that has no figure for the window gets one from its newest
   full measurement and the newest one before it that is at least as far back as the window (minus
   4 h), with both times shown. Limits: newest at most 48 h old, period at most 48 h longer than the
   window. Beyond that: no figure, as before.
2. **The two kinds are never added up.** "Attributed" and "not attributed" keep counting only folders
   measured inside the window. The others are listed below, under "Measured over another period".
   A folder there can lie inside one that is counted above, so they are not added to it.
3. **A folder that is never finished is measured in parts.** Cut off once, it goes first in the next
   snapshot and has the whole budget. Not finished then either, it is replaced by its subfolders and
   one key for the rest, named `<folder>\*`. One that was finished earlier gets a second whole try,
   because the PC may have been busy; a run by hand with a short budget is no whole try. That name
   lies inside the folder, so every exclusion that covers the folder covers the rest as well.
   Subfolders that hold other measured folders are split at once; every byte has one key.
   *What the parts are is decided once*: the snapshot that divides the folder stores the new keys
   before they are measured, and from then on the store says what the parts are. A later new
   subfolder counts as rest. A part that is gone is stored as 0 (only when the folder above it could
   be listed), and its last size is taken off the growth of the rest: a part that was renamed comes
   back as rest and has not grown. A folder with more than 200 subfolders is not split into them;
   only what is measured on its own is taken out of it. If the rest cannot be finished either, it is
   tried again a week later: in every round it would only cost a whole snapshot.
4. **At most a third of the time goes to what moves:** the folders whose last two sizes differ most
   (100 MiB or more), each in every second snapshot at most. The third is a limit for the walk, not
   only for when one may start; what went first because it was cut off counts towards it. A moving
   folder stopped by it is not stored as cut off and still has its ordinary turn. The rest goes
   stalest-first as before. With more than a third the full round would be longer than the 48 h that
   point 1 allows.
5. **The budget stays 120 s.** More would be paid by every user's disk, every 4 hours.

On a PC whose folders all fit, nothing is split and nothing changes except point 4's order. In a
history from before this change the tries with a whole budget are not marked: there a folder that
was never finished in five turns is split at once (six on the PC above), all others get their try.
Exclusions are unchanged: decided from the path before any listing, and no excluded folder is named.
The alert keeps the strict window, because a figure over a longer period must not raise an alarm; it
does see the parts, where it saw nothing before.

## Consequences

- What grew gets a name a day or two after installation instead of never on a large PC.
- A figure can be up to two days old; its dates say so.
- Keys of split folders stop getting new values.
- A folder stays split even if it shrinks later.
- The first two cut-offs of each very large folder still cost up to a whole snapshot each.
- A folder slower than 40 s never gets the extra turn of point 4, only its ordinary one, and its tries
  there are lost time: up to a third of every snapshot.
- Something really deleted in a part while something else grew in the rest shows as the difference,
  as it did when the folder was one.
- An exclusion that is taken back makes that folder appear as growth of what it lies in, as before.
- A deleted folder that was measured as a whole stays in the list for up to 48 h, with its dates.

## What the review of 2 Jan found

The first version asked the disk in every snapshot what the parts were, and let the rest wait until
every subfolder had been measured. A folder that got a new subfolder every four hours never had its
rest measured. Two folders of 100 s that kept changing took every snapshot, and the others were
measured once in five days. A renamed part read as growth, and the alert repeated it. With 20,000
subfolders planning alone took 18 s. All of it is covered by tests now, the second by a simulated
fortnight with 876 s of folders.

## Alternatives

- **Relax the window only:** figures over different periods would be added up and called "in a day".
- **A larger budget:** 876 s every 4 hours is not a background job.
- **The NTFS change journal:** exact and fast, but needs administrator rights.

## Addendum, 2 January 2027: second review (rev-gr5)

Exclusions were found safe; the figures were not. Changed:

- A part's loss is taken off a rest only when the part lost at least half its size and the rest
  grew by at least that loss (less 2%, and less 64 MiB) from its measurement with the part whole
  to its first measurement once the loss is seen. This covers a part that was renamed and made
  again under its name (it never reads 0), and no longer hides real growth when a part was
  deleted while nothing grew beside it. It is still possible for a real deletion and a growth of
  the same size in the same rest, in the same interval, to cancel out: that is the price.
- The rest is the part's own folder's rest whenever that rest exists. The climb to a rest further
  up is only for a folder that was never split itself. Before, an own rest whose last value was 0
  (normal for a folder that holds only subfolders) sent the loss up a level and counted it twice.
- Tests for `gone()` below an unreadable folder, and for the rules above, each failing with the
  fault planted again (11 plants).

Known and not changed:

- A folder that can neither be finished nor split keeps every snapshot incomplete, which switches
  off the new-folder rows (review finding 5). Changing what "complete" means touches the alert;
  it waits for data from real PCs.
- Two busy snapshots in a row split a folder that would fit (finding 6). Splitting costs nothing
  but more keys; the parts are still measured.
- A folder with more than 200 subfolders that needs more than 120 s is never measured in full;
  taking an exclusion back shows the folder as growth of the rest once; a deleted folder stays
  listed for 48 hours. All three were known.
