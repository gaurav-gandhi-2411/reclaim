# ADR-0050: Alerts name the cause of the growth, by one stated rule

Status: accepted. Scope: `reclaim.cause_text` (new), `reclaim.growth_alerts`, roadmap item 2c
(`docs/specs/product-roadmap.md` §4).

## Context

The 80% low-disk toast carried `Last 3 days: +18.0 GiB from <label>` and the growth toast
`C: grew 20.0 GiB in 3 days — 18.0 GiB from <label>`. Both listed the top contributors without
saying whether they explain the growth: three folders of 2 GiB under a 40 GiB jump read as a cause
they are not. 2c asks for "C: grew 18 GB in 3 days, mostly `<folder>` (agent scratch for
`<project>`)". Constraints: excluded projects are never listed, sized or probed (appear only as
one aggregate line); the growth alert stays opt-in (`[growth] alert_enabled = false`, default and
thresholds untouched, 4-week evaluation 18 Dec 2026 to 15 Jan 2027); the product is being renamed,
so no new user-visible string spells the product name.

## Decision

One module, `cause_text`, used by both alerts. Input: the volume's growth `T` over the window and
the existing attribution (`growth.contributors`: drilled, non-overlapping, exclusion-filtered
rows). The share base is `B = max(T, P)`, where `T` is the volume's net growth and `P` the sum
of the growing folders: a share of the attributed part alone would make 10 GiB of a 50 GiB jump
read as "mostly", and a share of net `T` alone would make +30 GiB of one folder read as "mostly"
of a +6 GiB net when other folders shrank by 20.

- **majority**: the top item (>= 1 GiB) explains more than 50% of `B`, and `P <= T`:
  `C: grew 18.0 GiB in 3 days, mostly sess (agent scratch for proj)`.
- **named**: no majority, but the top 1-3 items (each >= 1 GiB) together explain >= 50% of `B`
  (a single item at exactly half is named with its size):
  `C: grew 20.0 GiB in 3 days: alpha 8.0 GiB, bravo 7.0 GiB, charlie 5.0 GiB`.
- **offset** (`P > T`, others shrank): never "mostly"; the sentence is net and names the growers
  with signed sizes: `C: grew 6.0 GiB net in 3 days: alpha +30.0 GiB, partly offset by other
  folders shrinking`. A `T` of zero or below reads `C: changed +0.0 GiB net in 3 days: ...`; a
  NaN or negative `T` adds nothing to `B`.
- **spread**: growth exists but no 3 folders explain half of `B`: `..., spread across many folders`.
- **none**: no folder-level attribution (store has no fresh keys): `..., cause not attributed
  (the recorded folders do not explain it)`. Stale keys are dropped by the existing freshness limits, so stale
  attribution lands here instead of being quoted. If excluded projects grew by more than half
  of `T`, it reads `..., mostly in excluded projects (+18.0 GiB, not itemised)` instead. The 80%
  line stays silent in the none case (as on main) and, unlike the first draft, still shows a cause
  when the net is zero but a folder grew (cleanup plus regrowth).

Labels are only those attribution already gives: a `scratch` root reads "agent scratch for
`<project>`", every other kind keeps its own label (cache name, top-level folder, opaque folder).
No category is invented. The detector's own `Anomaly.explanation` is untouched (the eval and the
dashboard use it); the alert words the sentence from the same window and growth.

**Exclusions.** (1) Series are filtered by `hide_excluded` (path patterns: `[safety] deny` and
`*name*` globs, case-folded) before any text is built, as before. (2) New second line: a key whose
label, project or session matches an exclusion pattern, as written or as a Claude project slug
(`secret_proj` appears as `secret-proj`, `*/work/proj/*` as `C--work-proj`), is dropped even if its
path does not match. The slug match is `safety.slug_excluded`, factored out of
`agent_artifacts._slug_excluded` (now a thin wrapper) rather than duplicated. It fails closed: a
text that cannot be checked is treated as excluded. This is a best-effort layer, not a proof:
`re:` patterns are not applied to slugs, and a name that is in no label, project, session or path
is invisible to it. The same label was printed on main, so this also closes a pre-existing gap.
(3) The only mention of excluded projects is one sentence,
`Excluded projects: +30.0 GiB (not itemised)`, from the existing machine-wide aggregate series,
shown at >= 1 GiB, with no name, path or breakdown. The aggregate is not per volume, so it is
shown only when the store tracks exactly one volume and omitted otherwise. Dropped keys never
raise a share.

Thresholds, defaults and the opt-in gate are unchanged. `branding.PRODUCT_NAME` is added as the
single source for user-visible naming (routed into the growth toast sender only); AppUserModelID,
task names, paths and package names are not touched (rename migration 1c).

## Consequences

- Existing toast texts change (tests updated). The 80% line keeps main's trigger (any fresh
  contributor >= 1 GiB).
- **The button is not in this change.** `reclaim-notify:` is registered by the installer with a
  command that ignores the URI and always snoozes, so a second button on that scheme would snooze;
  the dashboard has no URL route and is not running when a scheduled task fires. A button needs
  an installer protocol-handler change plus a "start dashboard at category" entry point; that is
  an installer/rename-adjacent change and is left for a separate decision. The row's review
  category (`growth_api.review_category`) already exists for it.
- BELIEVED-not-measured: precision of "mostly" on real history; it is judged in the 4-week
  evaluation of the growth alert.

## Alternatives

- "Clear top share" below 50% (e.g. 40% and 1.5x the runner-up): rejected, "mostly" should mean
  majority; the list form is honest for the middle case.
- Share of attributed growth: rejected, it makes 10 GiB of a 50 GiB jump read as "mostly".
- Naming excluded growth by category without names: rejected, any breakdown aids inference.
- A new protocol URI and handler in this change: deferred (above).

## Addendum (26 Dec 2026, release review)

- **Excluded growth counts in the share base.** Volume +10 GiB, `alpha` +6 and excluded projects
  +25 used to read "mostly alpha". It now names `alpha` with its size. When several volumes are
  tracked the aggregate cannot be placed, so it is still not shown, but it can stop "mostly".
- **Many small folders read "spread across many folders"** when together they explain at least
  half. Before, no folder over 1 GiB always read as no folder history, which was false.

## Addendum (26 Dec 2026, second review)

- **Names are checked in one place, `growth.hide_excluded`**, for every reader. The dashboard, the API
  and `growth report` only tested the path, so a scratch folder of an excluded `my_proj` was shown under
  Claude's form of the name, `C--work-my-proj`. Such folders are no longer listed, measured or stored
  either; their size only enters the "Excluded projects" total.
- **"Offset by other folders shrinking" needs a recorded folder that shrank by 1 GiB**, and a gap of more
  than 1 GiB and 5% between the sums. Sizes are measured minutes apart; a small gap is not a finding.
  With a gap and nothing that shrank, the text says the folders grew by more than the drive did.
- **"Spread across many folders" needs the recorded folders to explain half of the growth.** Below that
  the cause is "not attributed". This replaces the rule that one folder at 20% read as "spread".
- **A folder created inside the window counts from zero** and is marked "(new folder)", when an earlier
  complete snapshot listed its parent and did not have it. The alert's own trigger is unchanged: only
  the sentence uses this, so the evaluation that ends on 15 Jan 2027 is not affected.
- **Changing the exclusion list starts a new "Excluded projects" series.** Before, adding an exclusion
  read as growth of excluded projects. For a week after a change, no figure is shown. Its samples now
  carry the time of the index scan they were read from.
- **The Simple page shows the server's sentence.** It had its own rule for "mostly", which contradicted
  the alert's.
- Without a figure for the drive itself there is no line. It used to print the folders' sum as the
  drive's growth.
