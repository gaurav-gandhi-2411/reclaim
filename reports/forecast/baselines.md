# Days-to-full forecast eval: baselines

Code SHA `565c027c8230030c96d5d517d3ebeac6d258dc41` (HEAD when generated), seed 42. No candidate forecaster yet, so the ship gate was not run. Coverage is n/a for baselines (they give no interval).

## Synthetic series (per series, per baseline)

| series | baseline | origins | abstain | scored | MAE d | median AE d | false crossings | missed alerts | false alerts | mean lead d |
|---|---|---|---|---|---|---|---|---|---|---|
| steady_growth | baseline_linear_7d | 79 | 0.00 | 79 | 4.3 | 2.9 | 0 | 0 | 0 | 14.8 |
| steady_growth | baseline_delta_7d | 79 | 0.00 | 79 | 12.6 | 5.7 | 0 | 0 | 0 | 18.8 |
| steady_with_bursts | baseline_linear_7d | 82 | 0.00 | 82 | 18.3 | 16.4 | 0 | 0 | 1 | 21.5 |
| steady_with_bursts | baseline_delta_7d | 82 | 0.00 | 82 | 24.8 | 12.7 | 0 | 0 | 0 | 19.5 |
| growth_weekly_cleanup | baseline_linear_7d | 71 | 0.00 | 71 | 13.2 | 8.3 | 0 | 0 | 0 | 14.0 |
| growth_weekly_cleanup | baseline_delta_7d | 71 | 0.00 | 71 | 12.3 | 6.3 | 0 | 0 | 0 | 14.0 |
| flat_noise | baseline_linear_7d | 113 | 0.57 | 0 | n/a | n/a | 1 | 0 | 0 | n/a |
| flat_noise | baseline_delta_7d | 113 | 0.52 | 0 | n/a | n/a | 11 | 0 | 0 | n/a |
| level_shift | baseline_linear_7d | 88 | 0.07 | 82 | 17.0 | 17.9 | 0 | 0 | 0 | 14.8 |
| level_shift | baseline_delta_7d | 88 | 0.08 | 81 | 18.2 | 12.7 | 0 | 0 | 1 | 47.8 |
| noisy_high_variance | baseline_linear_7d | 68 | 0.01 | 67 | 15.7 | 7.9 | 0 | 0 | 0 | 19.0 |
| noisy_high_variance | baseline_delta_7d | 68 | 0.22 | 53 | 288.9 | 15.2 | 0 | 0 | 3 | 49.0 |

## Real snapshots

- source `growth-copy.sqlite3`: 9 points over 46.73 d (1.25 d continuous), C: 74.5% used
- status: **insufficient history: longest continuous history 1.3 d, need >= 7+1; no observed crossing (every origin is right-censored; MAE not computable)**
