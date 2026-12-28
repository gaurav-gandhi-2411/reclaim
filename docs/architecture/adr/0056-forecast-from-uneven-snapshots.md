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
6. **The alert goes by a cautious figure, not by the best guess** (27 Dec 2026): the 50% quantile of
   real over predicted days, about 0.9 of the prediction. The rule, in `run_gap_eval.lowest_allowed`:
   the lowest quantile that stays within 22.5% false alerts in every usage pattern and on its worst
   disk, on development seeds. That is a tenth under the gate's 25%, because the rate has to hold on
   other disks too. The date shown would still be the best guess.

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

`reports/forecast/gaps-2026-12-27-at-snapshots.md`, code `dbc2b80`, 400 new seeds (2,400 disks per
pattern). "Point" is the same forecast with the alert on the best guess. False alerts: all disks, and
the worst kind of disk.

| Pattern | Missed, point / cautious | False alerts, all / worst | Error, days | Coverage | Gate |
|---|---|---|---|---|---|
| Always on | 21% / 17% | 10% / 19.9% | 8.3 | 0.78 | inconclusive |
| Nights off | 19% / 14% | 11% / 19.7% | 8.5 | 0.78 | fail |
| Weekends off | 18% / 14% | 9% / 22.4% | 7.8 | 0.78 | ship |
| 5-day hole | 31% / 25% | 11% / 19.5% | 10.4 | 0.73 | fail |
| Laptop (all three) | 23% / 19% | 9% / 22.2% | 9.6 | 0.75 | fail |
| One snapshot a day | 12% / 9% | 11% / 22.2% | 7.1 | 0.80 | ship |

- **Missed alerts fall by 3 to 6 points.** The share of false alerts rises by less than 1 point, and
  by 1.1 to 1.9 points on the worst disk. Their number rises by 16% to 24%, because there are more
  alerts.
- **All three failures include false crossings on the disk whose use jumps once:** the forecast says it
  will be full, and it never is, on 27 of 40, 104 of 136 and 47 of 180 dates. The 5-day hole also misses
  too many alerts (25%, over the 20% ceiling). Always on is inconclusive because of another disk, the
  steady one with bursts, which is also over the false-crossing cap in three patterns, though not
  surely. Both disks are the next thing to work on.
- **The two that ship are not settled.** On the 400 development seeds weekends off is inconclusive with
  the same forecast, on false crossings.
- **A bolder alert, the 30% quantile, misses 6% to 15%.** It is the lowest under the bare 25% on the
  development seeds, but on these seeds the worst laptop disk has 25.2% false alerts.
- With one snapshot a day the first forecast comes after 19 days (median), and every disk gets one. The
  slope is then a median over 19 days or more, so it follows a change of pace late.
- **The question is now asked at a snapshot, about once a day, as the app would.** It used to be asked at
  a fixed hour, which on most patterns could be a time the PC was off. With one snapshot a day most dates
  were lost, and a review found that 48 of 50 disks without an answer had never been asked. The figures
  are therefore not comparable with the table above.
- **The choice of 50% is a close call.** The rule was first run on 100 development seeds and gave 20%
  (`alert-rule-development-100-seeds.md`). The rates differed so much from an earlier set of 100 that it
  was run again on 400, which gave 50% (`alert-rule-development-round2.md`) and was used. There the 45% quantile
  is over the limit by 0.05 points, while such a rate is known to about 2.3. A limit of 23% would give
  40%, one of 22% the best guess. A first version of this section
  gave the 35% quantile with a reason that was not true.

## Third round, 28 Dec 2026: one-time jumps are not a pace

A big download or a cleanup is an event. The rule finds a jump of at least 5% of the disk, takes it out
of the pace and keeps it in the level. Two jumps the same way within 28 days are a habit and stay in.

`reports/forecast/jumps-2026-12-28-before.md` and `jumps-2026-12-28-after.md`, code `310706c`, one base seed
for both, 400 new seeds (2,400 disks per pattern). Before is the second round's rule with its 50% alert,
after is the new rule with the 45% alert that the same selection rule now gives.

| Pattern | Missed, before / after | False alerts, before / after | Worst disk, before / after | Error, days | Gate, after |
|---|---|---|---|---|---|
| Always on | 17.4% / 16.4% | 9.0% / 8.3% | 16.5% / 13.6% | 8.3 / 7.9 | fail |
| Nights off | 14.1% / 13.1% | 10.0% / 9.4% | 16.7% / 14.5% | 8.4 / 8.1 | fail |
| Weekends off | 15.2% / 14.0% | 7.4% / 6.7% | 19.4% / 16.9% | 7.7 / 7.4 | inconclusive |
| 5-day hole | 24.1% / 22.0% | 10.3% / 9.5% | 16.7% / 14.1% | 10.3 / 10.0 | fail |
| Laptop (all three) | 18.3% / 15.9% | 8.0% / 8.0% | 18.7% / 16.2% | 9.5 / 9.1 | fail |
| One snapshot a day | 9.2% / 8.6% | 8.7% / 9.0% | 18.6% / 19.0% | 7.0 / 7.0 | ship |
| **All** | **16.4% / 15.0%** | **9.0% / 8.6%** | | | |

- **The rule itself does not lower the missed alerts.** With both alerts at 45% they go from 14.7% to 15.0%,
  and false alerts from 9.2% to 8.6%. The rule buys fewer false alerts, and the bolder alert spends part of
  that on fewer missed ones. On 110 other development seeds, paired per seed, the rule alone changes
  false alerts by -0.60 points (95% interval -0.84 to -0.36) and missed ones by +0.15 (-0.06 to +0.39).
- **The move from 50% to 45% is a coin flip, and the rule did not earn it.** One snapshot a day decides
  it, where no jump is ever called: 22.44% now against 22.55% in the second round, with a limit of
  22.5%. Such a rate is known to about 2.3 points. Only the shared calibration moved.
- **It does not pass the gate, and the term this round was aimed at got worse.** False crossings on the disk
  whose use jumps once rose in four patterns: 17 to 22 of 42 dates (always on), 37 to 48 of 69 (nights off),
  137 to 152 of 195 (5-day hole), 58 to 64 of 204 (laptop).
- **No rule about jumps can lower that term.** On 400 development seeds all 298 such dates lie before the
  jump, and in 289 the cleanup came before the date the forecast gave. The pace was right, and a cleanup
  that nobody could know of prevented the crossing. The number rises because the interval got narrower
  (upper ratio 1.43 to 1.39), and a forecast whose upper end is past the horizon does not count as one.
  The gate is not changed for this; it is written down for whoever looks at the gate next.
- **A first version was wrong with one snapshot a day.** It compared up to twelve snapshots on each side,
  which is two days on a PC that is always on and twelve on this one. Noise then looked like jumps,
  and false alerts on the noisy disk rose from 14% to 32%. The sweep that chose the 5% had left that pattern out;
  the full development run found it. Each side is now also limited to 1.9 days, so with one snapshot a day
  no jump is called at all.
- With the 5-day hole 22% of the alerts are missed, still over the 20% ceiling.
- **Known limit:** a long hole on a disk that fills fast can look like a cleanup. At 12 GB a day on 1 TB, a
  5-day hole is taken for a fall of 60 GB, and the pace comes out as 12 a day of use instead of 7.5
  a calendar day: too early a date. It takes a pace times hole of 5% of the disk, which no simulated
  disk reaches (BELIEVED), so these figures do not show it. To settle before the forecast is shown.
- The 5% comes from 40 development seeds and four patterns, with 1%, 3% and 5% tried: false alerts 8.5%,
  8.5% and 8.0% (8.8% without the rule), missed 147, 146 and 146 of 800 (157 without). That sweep was
  made with the first version and is not in the reports.

The round is closed, as agreed. The forecast stays hidden.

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
