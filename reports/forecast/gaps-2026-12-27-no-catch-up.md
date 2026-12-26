# Forecasts on a PC that is not always on

Code `6df95a68b8bc43149857e3fd99c74c9e1ed9eddf`, base seed 7223904329611896045, 100 held-out seeds x 6 disks per setting. Origins at which the PC is off are left out. MAE is over each forecaster's own answers; the common-support line compares them on the same origins. Baselines have no interval, so coverage is n/a.

## nights_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 3/600 | 4/35159 | 7.5 | 4.8 | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_delta_7d` | 3/600 | 4/35159 | 22.3 | 8.6 | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_linear_7d_gaps` | 600/600 | 23579/35159 | 12.0 | 6.9 | n/a | n/a | 0.23 | 0.009 | 1737/4097 | 321/500 | 7.2 |
| `baseline_delta_7d_gaps` | 600/600 | 23185/35159 | 13.6 | 7.9 | n/a | n/a | 0.26 | 0.050 | 2221/4291 | 329/500 | 7.2 |
| `theil_sen_14d` | 0/600 | 0/35159 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `theil_sen_gaps` | 600/600 | 23560/35159 | 8.4 | 4.4 | 0.80 | 27.1 | 0.22 | 0.001 | 1263/4038 | 275/500 | 8.2 |

Same origins (n = 19477): `baseline_linear_7d_gaps` 11.7 d, `baseline_delta_7d_gaps` 13.6 d, `theil_sen_gaps` 8.2 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-alert rate 0.313 (95% CI 0.278-0.349) > 0.250 on pooled (1263 of 4038 alerts)
- failed: false-alert rate 0.321 (95% CI 0.254-0.396) > 0.250 on scenario growth_weekly_cleanup+nights_off (271 of 844 alerts)
- failed: false-alert rate 0.336 (95% CI 0.263-0.416) > 0.250 on scenario level_shift+nights_off (346 of 1030 alerts)
- failed: false-alert rate 0.374 (95% CI 0.279-0.462) > 0.250 on scenario noisy_high_variance+nights_off (161 of 431 alerts)
- failed: missed-alert rate 0.550 (95% CI 0.509-0.595) > the 20% ceiling (275 of 500 crossings missed), whatever the baselines miss
- inconclusive: inconclusive, point over cap: false-alert rate 0.284 (95% CI 0.204-0.370) straddles the 0.250 cap on scenario steady_growth+nights_off: run more seeds
- inconclusive: inconclusive, point over cap: false-alert rate 0.276 (95% CI 0.197-0.359) straddles the 0.250 cap on scenario steady_with_bursts+nights_off: run more seeds

## laptop

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/600 | 0/24138 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_delta_7d` | 0/600 | 0/24138 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_linear_7d_gaps` | 600/600 | 14429/24138 | 14.0 | 8.4 | n/a | n/a | 0.30 | 0.018 | 1315/2707 | 334/500 | 7.3 |
| `baseline_delta_7d_gaps` | 600/600 | 14200/24138 | 15.4 | 9.3 | n/a | n/a | 0.32 | 0.038 | 1443/2789 | 344/500 | 7.2 |
| `theil_sen_14d` | 0/600 | 0/24138 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `theil_sen_gaps` | 600/600 | 14539/24138 | 9.2 | 5.3 | 0.77 | 27.1 | 0.27 | 0.002 | 773/2508 | 298/500 | 8.0 |

Same origins (n = 11533): `baseline_linear_7d_gaps` 13.8 d, `baseline_delta_7d_gaps` 15.0 d, `theil_sen_gaps` 8.9 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-alert rate 0.308 (95% CI 0.269-0.348) > 0.250 on pooled (773 of 2508 alerts)
- failed: false-alert rate 0.426 (95% CI 0.336-0.517) > 0.250 on scenario level_shift+laptop (291 of 683 alerts)
- failed: missed-alert rate 0.596 (95% CI 0.553-0.640) > the 20% ceiling (298 of 500 crossings missed), whatever the baselines miss
- inconclusive: inconclusive, point over cap: false-alert rate 0.277 (95% CI 0.198-0.363) straddles the 0.250 cap on scenario steady_growth+laptop: run more seeds
- inconclusive: inconclusive, point over cap: false-crossing rate 0.170 (95% CI 0.000-0.410) straddles the 0.1 cap on scenario steady_with_bursts+laptop: run more seeds
- inconclusive: inconclusive: false-alert rate 0.225 (95% CI 0.153-0.314) straddles the 0.250 cap on scenario steady_with_bursts+laptop: run more seeds
- inconclusive: inconclusive, point over cap: false-alert rate 0.275 (95% CI 0.194-0.362) straddles the 0.250 cap on scenario growth_weekly_cleanup+laptop: run more seeds
- inconclusive: inconclusive: false-crossing rate 0.069 (95% CI 0.000-0.160) straddles the 0.1 cap on scenario level_shift+laptop: run more seeds
- inconclusive: inconclusive, point over cap: false-alert rate 0.298 (95% CI 0.199-0.406) straddles the 0.250 cap on scenario noisy_high_variance+laptop: run more seeds
- inconclusive: inconclusive: coverage 0.546 (95% CI 0.492-0.601) straddles the 0.5 floor on scenario level_shift+laptop: run more seeds
