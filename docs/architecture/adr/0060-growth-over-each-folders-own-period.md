# ADR-0060: The growth view compares each folder over the period it was measured

Status: accepted (1 Jan 2027). Changes the view of ADR-0046; the alert and the forecast are untouched.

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
   measured inside the window. The others are listed below, under "Measured over a longer time".
3. **A folder that is never finished is measured in parts.** Cut off once, it goes first in the next
   snapshot and has the whole budget. Cut off again, it is replaced by its subfolders and one key for
   the rest, named `<folder>\*`. That name lies inside the folder, so every exclusion that covers the
   folder covers the rest as well. Subfolders that hold other measured folders are split at once; every
   byte has one key. What the parts are is decided once: a later new subfolder counts as rest, so that
   no byte changes keys and reads as growth. A folder with more than 200 subfolders is not split into
   them; only what is measured on its own is taken out of it. If that cannot be finished either, it is
   tried again a week later: in every round it would only cost a whole snapshot.
4. **A third of the time goes to what moves:** the folders whose last two sizes differ most (100 MiB or
   more), each in every second snapshot at most. The rest goes stalest-first as before. More than a
   third would make the full round longer than the 48 h that point 1 allows.
5. **The budget stays 120 s.** More would be paid by every user's disk, every 4 hours.

On a PC whose folders all fit, nothing is split and nothing changes except point 4's order.
Exclusions are unchanged: decided from the path before any listing, and no excluded folder is named.
The alert keeps the strict window, because a figure over a longer period must not raise an alarm; it
does see the parts, where it saw nothing before.

## Consequences

- What grew gets a name a day or two after installation instead of never on a large PC.
- A figure can be up to two days old; its dates say so.
- Keys of split folders stop getting new values; their old ones were lower bounds, never used.
- A folder stays split even if it shrinks later.
- The first two cut-offs of each very large folder still cost up to a whole snapshot each.

## Alternatives

- **Relax the window only:** figures over different periods would be added up and called "in a day".
- **A larger budget:** 876 s every 4 hours is not a background job.
- **The NTFS change journal:** exact and fast, but needs administrator rights.
