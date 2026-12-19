# Days-to-full forecast eval: baselines

Code SHA `790d14258ee7813e52d3121035c44de6c6447dd4`, seed 42. No candidate forecaster yet: the baselines are run through the ship gate as if they were candidates, and (having no intervals) cannot pass it.

Definitions. **Lead time** = crossing minus the start of the final run of alerts (point <= 14 d) that continues to the last origin before the crossing, bridging at most one non-alert day; **missed** = no such run, or one shorter than 7 d; an alert is **false** if no crossing was observed within alert + 7 d, or it precedes the final run. **Coverage** counts a censored origin whose interval ends inside the observed window as a miss; **censored excluded** are the origins whose interval reaches past the window (undetermined, left out). Point forecasts are clipped at the 90-day horizon before scoring; abstention is counted only over origins whose truth is a crossing. Origins stop at the first crossing.

## Synthetic series (per series, per baseline)

| series | baseline | origins | abstain | abstain on crossings | scored | MAE d | median AE d | coverage | censored excluded | false crossings | alerts | false alerts | missed | mean lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| steady_growth | baseline_linear_7d | 77 | 0.00 | 0.00 | 77 | 4.4 | 3.1 | n/a | 0 | 0/0 | 12 | 1 | 0/1 | 11.8 |
| steady_growth | baseline_delta_7d | 77 | 0.00 | 0.00 | 77 | 9.5 | 6.1 | n/a | 0 | 0/0 | 10 | 3 | 1/1 | 6.8 |
| steady_with_bursts | baseline_linear_7d | 78 | 0.00 | 0.00 | 78 | 15.9 | 15.3 | n/a | 0 | 0/0 | 18 | 11 | 1/1 | 6.5 |
| steady_with_bursts | baseline_delta_7d | 78 | 0.00 | 0.00 | 78 | 16.8 | 13.8 | n/a | 0 | 0/0 | 16 | 10 | 1/1 | 6.5 |
| growth_weekly_cleanup | baseline_linear_7d | 68 | 0.00 | 0.00 | 68 | 11.5 | 9.0 | n/a | 0 | 0/0 | 12 | 4 | 0/1 | 8.0 |
| growth_weekly_cleanup | baseline_delta_7d | 68 | 0.00 | 0.00 | 68 | 11.4 | 6.5 | n/a | 0 | 0/0 | 13 | 0 | 0/1 | 14.0 |
| flat_noise | baseline_linear_7d | 113 | 0.57 | n/a | 0 | n/a | n/a | n/a | 0 | 1/113 | 0 | 0 | 0/0 | n/a |
| flat_noise | baseline_delta_7d | 113 | 0.52 | n/a | 0 | n/a | n/a | n/a | 0 | 11/113 | 0 | 0 | 0/0 | n/a |
| level_shift | baseline_linear_7d | 88 | 0.07 | 0.07 | 82 | 16.9 | 17.9 | n/a | 0 | 0/0 | 14 | 0 | 0/1 | 14.8 |
| level_shift | baseline_delta_7d | 88 | 0.08 | 0.08 | 81 | 18.0 | 12.7 | n/a | 0 | 0/0 | 17 | 8 | 0/1 | 8.8 |
| noisy_high_variance | baseline_linear_7d | 63 | 0.02 | 0.02 | 62 | 14.8 | 8.6 | n/a | 0 | 0/0 | 8 | 5 | 1/1 | 3.0 |
| noisy_high_variance | baseline_delta_7d | 63 | 0.22 | 0.22 | 49 | 21.3 | 16.8 | n/a | 0 | 0/0 | 14 | 10 | 1/1 | 5.0 |

## Pooled over all synthetic series

| series | baseline | origins | abstain | abstain on crossings | scored | MAE d | median AE d | coverage | censored excluded | false crossings | alerts | false alerts | missed | mean lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| pooled | baseline_linear_7d | 487 | 0.15 | 0.02 | 367 | 12.7 | 8.2 | n/a | 0 | 1/113 | 64 | 21 | 2/5 | 8.8 |
| pooled | baseline_delta_7d | 487 | 0.16 | 0.06 | 353 | 15.1 | 9.9 | n/a | 0 | 11/113 | 70 | 31 | 3/5 | 8.2 |

## Ship gate verdict for each baseline (as candidate vs the other)

- `baseline_linear_7d`: ship = **False**
  - coverage n/a: no countable intervals (none given, or none usable)
  - false-alert rate 0.328 > 0.25 on pooled (21 of 64 alerts)
  - false-alert rate 0.611 > 0.25 on series steady_with_bursts (11 of 18 alerts)
  - false-alert rate 0.333 > 0.25 on series growth_weekly_cleanup (4 of 12 alerts)
  - false-alert rate 0.625 > 0.25 on series noisy_high_variance (5 of 8 alerts)
- `baseline_delta_7d`: ship = **False**
  - coverage n/a: no countable intervals (none given, or none usable)
  - MAE 15.076392041653403 d does not beat baseline_linear_7d (12.434094092018404) on common support
  - false-alert rate 0.443 > 0.25 on pooled (31 of 70 alerts)
  - false-alert rate 0.300 > 0.25 on series steady_growth (3 of 10 alerts)
  - false-alert rate 0.625 > 0.25 on series steady_with_bursts (10 of 16 alerts)
  - false-alert rate 0.471 > 0.25 on series level_shift (8 of 17 alerts)
  - false-alert rate 0.714 > 0.25 on series noisy_high_variance (10 of 14 alerts)

## Real snapshots

- source `growth-copy.sqlite3` (sha256 `59060616623c67569f3774b9491ed24c4575634245e32a30c90ac6c334949939`): 9 points over 46.73 d (1.25 d continuous), C: 74.5% used
- status: **insufficient history: longest continuous history 1.3 d, need >= 7+1; no observed crossing (every origin is right-censored; MAE not computable)**
