# ADR-0056: Forecast from uneven snapshots, and catch up after sign-in

Date: 2026-12-27. Status: input rule accepted; the forecast itself stays off until it passes the gate.

## Context

The forecasters in the harness ask for 7 or 14 days of snapshots without a long hole. A laptop is off at
night and at weekends. On the simulated laptop the two baselines and the 14-day reference answer on 0 of
600 disks, and on the one real machine we have, 54 days of calendar time hold 3.1 observed days.

## Decision

1. **Any two snapshots give a rate, weighted by the time between them.** The forecast's slope is the
   weighted median of those rates (`evals/forecast/gap_tolerant.py`). A hole is one long pair.
2. **The minimum is 7 observed days and 20 snapshots, not continuous days.** Time between two snapshots
   counts as observed when they are at most 24.5 hours apart. A longer hole counts as nothing. The window
   goes back until 14 days are observed and it holds 20 snapshots, and never more than 28 calendar
   days. (Until 27 Dec 2026 it stopped at the 14 days, so one snapshot a day never gave a forecast.)
3. **Rates are per calendar day.** "Full in N days" is a date, and days switched off are part of how the
   machine is used.
4. **A snapshot that is overdue is taken 2 minutes after sign-in or unlock.** The task already made up for
   a missed run, but 8 to 10 minutes after the PC was back (three boots measured), so a shorter session
   left nothing. The usual minimum interval between snapshots still applies.
5. **No gate threshold is changed, and the forecast is not shown in the product.**
6. **The alert goes by a cautious figure, not by the best guess** (27 Dec 2026): the 35% quantile of
   real over predicted days, about 0.8 of the prediction. It is the lowest quantile that kept false
   alerts under the gate's 25% in every usage pattern and on its worst disk, on development seeds.
   The date shown would still be the best guess.

## Evidence

`reports/forecast/gaps-2026-12-27.md`: 100 seeds the candidate had never seen, 6 disks each, five usage
patterns. The baselines cannot answer on most of these, so their arithmetic also runs behind the new input
rule; those are the baselines below.

| Pattern | Error, days (candidate / baselines) | Interval coverage | Missed alerts | Gate |
|---|---|---|---|---|
| Always on | 8.0 / 10.9 and 13.5 | 0.79 | 21% | inconclusive |
| Nights off | 8.3 / 11.7 and 13.6 | 0.79 | 27% | fail |
| Weekends off | 7.7 / 12.7 and 13.3 | 0.79 | 22% | inconclusive |
| 5-day hole | 10.1 / 11.9 and 15.1 | 0.74 | 32% | fail |
| Laptop (all three) | 9.3 / 13.9 and 15.4 | 0.76 | 40% | fail |

- The candidate has the smallest error on every pattern, on the same dates as the baselines.
- **It does not pass the gate.** The limit for missed alerts is 20%. The baselines miss more (35% to 50%),
  but the limit is absolute. After a 5-day hole it also predicts a crossing that never comes too often on
  the disk whose use jumps once (22 of 32 dates).
- These seeds have now been looked at. A new version needs new seeds.

The same seeds with no snapshot at all after switching on
(`reports/forecast/gaps-2026-12-27-no-catch-up.md`), the candidate only:

| Pattern | Missed alerts without / with | False alerts without / with | Error, days |
|---|---|---|---|
| Nights off | 55% / 27% | 31% / 9% | 8.4 / 8.5 |
| Laptop | 60% / 40% | 31% / 9% | 9.2 / 9.5 |

A snapshot after switching on does not make the answers more exact; it makes them available: right after
the PC is back the newest snapshot is too old, and without a new one there is no answer.

**This table does not measure the new sign-in trigger (corrected after review).** The task already made
up for a missed run after 8 to 10 minutes. The reviewer simulated that delay on 60 other disks: missed
alerts were 28% with it and 26% with the new 2 to 5 minutes (nights off), and 47% with both (laptop). So
the old task already gave nearly all of the gain. What the trigger adds is a snapshot in sessions
shorter than about 10 minutes, and the simulated sessions last 12 to 16 hours, so that is not measured.

## Second round, 27 Dec 2026: one snapshot a day, and the cautious alert

`reports/forecast/gaps-2026-12-27-cautious-alert.md`, code `e410c50`, 100 new seeds. "Point" is the same
forecast with the alert on the best guess. False alerts: all disks, and the worst kind of disk.

| Pattern | Missed, point / cautious | False alerts, all / worst | Error, days | Coverage | Gate |
|---|---|---|---|---|---|
| Always on | 23% / 11% | 9% / 17% | 8.4 | 0.78 | ship |
| Nights off | 27% / 16% | 10% / 17% | 8.6 | 0.78 | ship |
| Weekends off | 22% / 10% | 8% / 21% | 7.9 | 0.79 | inconclusive |
| 5-day hole | 32% / 17% | 10% / 17% | 10.3 | 0.74 | fail |
| Laptop (all three) | 38% / 22% | 9% / 19% | 9.9 | 0.76 | inconclusive |
| One snapshot a day | 38% / 23% | 12% / 23% | 7.2 | 0.79 | inconclusive |

- **Missed alerts fall by 11 to 16 points; false alerts rise by 1 to 2.**
- **A verdict of "ship" here is not settled.** On the 100 development seeds the same code gets
  "inconclusive" for always on and nights off, and the laptop fails there too. Runs this size are too small
  for the per-disk limits; a decision to show the forecast needs more seeds, and real PCs.
- **The 5-day hole still fails**, and not because of the alert: on the disk whose use jumps once, the
  forecast predicts a crossing that never comes on 27 of 40 dates. That is the next thing to work on.
- With one snapshot a day the first forecast comes after 19 days (median), and 360 of 600
  disks get one. Why the other 240 do not is not broken down.
- The figures are not comparable with the table above. The simulation used to ask for forecasts in the
  minutes after sign-in, before that day's snapshot, which the app never does; those moments are out now.
- On these seeds the 25% quantile would have missed fewer alerts, just at the limit in one case. The
  choice was made before they were drawn and is not changed to fit them. The full trade-off per pattern
  is in the report, and that of the development seeds in
  `reports/forecast/alert-rule-development-2026-12-27.md`.
- A 36 hour limit for "observed" time was tried and gave nothing.

## Consequences

- With a PC that is on for several hours a day, a first forecast is possible about a week after
  installing.
- A snapshot that fails stays due, so it is tried again after each sign-in or unlock.
- A rate that changed during a hole is seen late: that is where most missed alerts come from
  (BELIEVED, from the patterns that fail; not broken down per alert).
- The simulated laptop is a model: habits are regular, and use moves into the hours the PC is on. One real
  machine is not enough to check that. The beta reports should carry snapshot times and sizes.

## Alternatives

- **Fill holes by interpolation and keep the old rule.** Rejected: invented points narrow the interval.
- **Count only the hours the PC is on.** Rejected: the answer has to be a date.
- **Relax the limit for missed alerts.** Rejected: it was set before the results were known.
