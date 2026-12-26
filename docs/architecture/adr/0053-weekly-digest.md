# ADR-0053: Weekly digest, computed from the clean audit log

Status: accepted. Scope: `reclaim.digest`, `reclaim.api.digest_api`, `GET /api/digest`, the "Your
week" panel, the weekly auto-clean toast. Roadmap item 2d (`docs/specs/product-roadmap.md` §4).

## Context

2d asks for a toast plus a dashboard page after each weekly clean: what was cleaned, what was
skipped and why, growth this week with its causes, the forecast, and suggested review actions.
Local only. Excluded projects must never be named.

## Decision

- **No new state.** The digest is computed on request from two files that already exist: the clean
  audit log (`data/regenerable_audit.jsonl`) and the growth store.
- **Bytes come from the audit log, not the deletion manifest** the spec names. The same deleters
  write both. The manifest has no per-category total and lists tool runs (pip, npm, uv) without
  their files, so the audit row is the only place every category has one figure.
- **The window is the last 7 days, over every applied run**, not "the last run": a sign-in retry
  that only cleans one busy tool would otherwise replace the Sunday clean's digest. Freed bytes add
  up; what was left alone is taken from the newest run that looked at each item.
- **Skips are shown with a reason only when it means something to the user** (browser open, in use,
  no access, excluded, failed). A tool that is not installed is not listed.
- **Growth** is the ADR-0050 sentence over 7 days, with the VIEW's freshness limit (6 h, not the
  alert's 1 h: snapshots are 4-hourly, so 1 h left the line out most of the time, next to a review
  list that did show growth). Item labels are shown without the folder path some of them carry.
- **Forecast: a fixed "no forecast yet" line.** No forecaster has passed the ship gate in
  `evals/forecast`, so no date is printed. It changes only together with one that has.
- **Review suggestions** are up to three growing folders that have a review category, with their
  growth. A growth figure is not a promise of reclaimable space.
- **Exclusions.** Entries skipped because of an exclusion are a count, never a path. Review rows go
  through the same name check as the alerts, including the slug form.
- **Toast.** The existing weekly toast gains the growth sentence as a third line, on scheduled runs
  only. When it is sent is unchanged.

## Consequences

- The toast has no button that opens the digest: a button needs the installer's protocol handler
  to change (ADR-0050, same limit).
- After an old audit log is deleted the digest is empty until the next clean.
- The 7-day growth line needs about 7 days of snapshots. After a longer pause it is absent, and the
  panel says so.

## Alternatives

- Store a digest file after each clean: rejected, a second copy of the same facts that can go stale.
- A separate tab: rejected for now, the panel sits beside "What changed", which it summarises.

## Addendum (26 Dec 2026, second review)

- The growth sentence says when it was measured, and that it predates the last clean when it does. In the
  toast it starts with "Before this clean:".
- The forecast line says the feature is still being tested. "Not enough history" was not the reason.
- One damaged row in the snapshot store no longer breaks the page.

## Addendum (27 Dec 2026): the toast opens the digest

- The weekly toast has a "See your week" button. The installer registers `reclaim-digest:` for the
  current user with the fixed command `reclaim.exe dashboard --open-digest`, and the uninstaller removes
  it. Any web page may try to open the link; all it can do is open the local dashboard.
- A dashboard that is already running is used. Otherwise one is started, as from the Start menu.
- The page shows the advanced view for that visit, because the panel is only there, and does not change
  the saved choice.
- The button is left out where the link is not registered (a run from source, or a copy updated without
  the installer).
