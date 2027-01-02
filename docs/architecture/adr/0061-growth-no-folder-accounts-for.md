# ADR-0061: growth that no measured folder accounts for is a row of its own

Status: accepted, 2 January 2027. Builds on ADR-0060.

## Context

The growth report compares a volume's used space with the folders measured in the same window.
What the folders do not account for was shown only as "not attributed" in the volume's line, so
the list of causes looked complete when it was not.

Measured on the installed growth store (copy of 2 Jan 2027, 16:30; run of the report from this
branch on it): over the last day C: grew 14.8 GiB. The page file accounts for 4.8 GiB. Nothing
else has a figure for that window, so 10.0 GiB had no row at all. Over 31 Dec to 2 Jan, the part
of C:'s used space outside any measured folder grew from 8.7-27 GiB to 50.2 GiB.

The causes of that part are of two kinds:

- places the app never reads: excluded folders, folders it cannot read, System Volume
  Information, other Windows accounts;
- folders it reads, but that have no complete figure for the window yet (ADR-0060 measures big
  folders over several snapshots).

## Decision

- `growth.unseen_growth()` gives, per volume with a figure for the window and a positive
  "not attributed" part, that part as one row. The row names up to five folders of that volume
  that have no figure for the window: folders never measured in full first, then the biggest by
  their last size. Folders already listed with their own period (ADR-0060) are not named again.
  Kinds `opaque` and `sysfile` are not named.
- The API returns it in `unseen_rows` (kind `unseen`, no review link, a `note` saying where the
  rest can be). The folder rows in `rows` keep their contract. The page ranks both together by
  size. The command line prints it after the folder rows, and `--json` adds `unseen`.
- The series are read after `hide_excluded`, so an excluded folder is never named.

## Consequences

- The list now adds up to the volume's growth for the window. The note says which areas the app
  cannot see, instead of leaving a gap.
- The figure is a remainder: it carries every measuring error of the folder figures too. It is
  never used for an alert.
- The named folders are candidates, not causes: a folder without a figure can have grown by
  nothing.

## Alternatives

- Measure C:\Windows and the other blind folders in every snapshot: rejected for now, it costs
  snapshot time on every PC, and the excluded and unreadable areas would stay blind anyway.
- Keep the gap in the volume line only: that is what hid 10 GiB on 2 Jan.

## Addendum, 2 January 2027: second review (rev-gr5)

- The figure is now the volume's change less the net change of the topmost folders measured in
  the window, so folders that shrank count. Before, only growing folders were taken off: a drive
  that grew 10 while measured folders went +5 and -3 showed 5 instead of 8, and a drive that lost 5
  while a folder lost 17 showed no row at all. This figure can differ from the volume line's "not
  attributed", which still counts growing folders only.
- Folders only ever cut off are named too (they are in the store as keys without a full
  measurement; `with_unmeasured_keys` adds them after the exclusion filter). Before, they could not
  be named, although they are the folders most likely behind the rest.
- A folder not seen by any measurement for 7 days is not named (it may be gone), and a folder
  that is split is not named beside its parts.
