# ADR-0057: A beta report the tester reads, saves and sends

Date: 2026-12-27. Status: accepted. First part of roadmap 3a.

## Context

The beta has gates (still in use, space freed, useful alerts, no lost data) and no server and no
telemetry. The numbers have to come from testers who choose to send them.

## Decision

1. **Settings has an "Export beta report" button.** It shows the whole file; a second button saves exactly
   the text on screen. The app never sends it and never writes it by itself.
2. **The report holds numbers, dates, flags and names from this program's own code.** No text is copied
   from a log. A rule key must be on the clean's own list and an event name on `beta_events.EVENTS`, which a
   test keeps equal to the names in the code; anything else is counted as "other". A pattern was tried
   first and dropped: `notes.txt` looks like an event name.
3. **Contents:** app version, Windows build, whether the weekly clean is on, per week (up to 26) what the
   cleans freed by rule and what failed, each drive's used bytes over time, and warnings and errors by name.
   Drives are numbered, not named.
4. **A test fixes the list of fields.** A new field is a decision about what testers are asked to send.

5. **Alerts shown are recorded, and can be marked.** `data/alerts.jsonl` gets a line when Windows accepts
   an alert (low space or fast growth): kind and time, not the text, because the text names a folder. The
   Overview lists the last 30 days with "Useful" and "Not useful"; a second click takes the answer back.
   The report holds kind, minute and answer. A mark is read back before the page says it was saved.
6. **Features used are counted per week** (30 Dec 2026), in `data/logs/features.json`: a name from a list in
   `feature_use.py` and a number. Counted is an accepted request the user started: not a refused one, not a
   preview, not a list the page loads by itself, and an assistant's request only once the user said yes. What
   was scanned or cleaned is not kept.
7. **Forecast against actual needs no field.** The report has every drive's snapshots, so
   `scripts/add_up_beta_reports.py` asks the forecaster at each past day and compares its answer
   with what came. A pair stored by the app would only fit the version that made it.

## Consequences

- The rule names show which browsers and developer tools the tester uses. The page and PRIVACY.md
  say so.
- The drive history shows when the PC was on, to the minute. The forecaster needs it (ADR-0056), and the
  page says that the report shows how full the drives were over time.
- "Shown" means Windows accepted it. Focus Assist can still hold an alert back, so an unmarked alert may
  never have been seen: the share of useful alerts must be taken over the marked ones, with the number of
  unmarked ones beside it.
- A feature count says a request was accepted, not that the work succeeded. Time spent looking at a page
  is not counted at all, and loading the page again counts as opening it again. The Overview's quick clean
  counts as a clean from a list. Moving a folder back, and deleting the original after a move, are not counted.
- The count is written after the answer has gone out. One that cannot be written is lost; it never delays or
  fails what the user asked for.
- Errors are counted in the current log file only, which is replaced at 5 MB. They are recent errors, not
  a total.
- Numbers are not checked for sense. Someone who edits the local files first can put odd numbers in
  their own report.
- Two processes that write the alert record in the same instant can lose a line. It gets a few a day.
- The report has no id. Two reports from one tester are matched by hand.

## Alternatives

- **Extend "Copy diagnostics".** Rejected: it contains the log, and the log contains paths.
- **Remove paths from the log text.** Rejected: a filter that misses one shape leaks it. Here nothing is
  let through unless it is on a list.
