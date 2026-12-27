# Forecasts on a PC that is not always on

Code `e410c500a31c568585ca78a2d53b9beb8832f047`, base seed 3798536264756747628, 100 held-out seeds x 6 disks per setting. Origins at which the PC is off are left out. MAE is over each forecaster's own answers; the common-support line compares them on the same origins. Baselines have no interval, so coverage is n/a.

## always_on

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 600/600 | 33878/39784 | 11.3 | 6.5 | n/a | n/a | 0.01 | 0.002 | 1289/5550 | 176/500 | 9.7 |
| `baseline_delta_7d` | 600/600 | 32944/39784 | 13.6 | 8.0 | n/a | n/a | 0.07 | 0.062 | 2293/5960 | 204/500 | 9.0 |
| `baseline_linear_7d_gaps` | 600/600 | 33878/39784 | 11.3 | 6.5 | n/a | n/a | 0.01 | 0.002 | 1289/5550 | 176/500 | 9.7 |
| `baseline_delta_7d_gaps` | 600/600 | 32944/39784 | 13.6 | 8.0 | n/a | n/a | 0.07 | 0.062 | 2293/5960 | 204/500 | 9.0 |
| `theil_sen_14d` | 600/600 | 30084/39784 | 7.8 | 3.9 | 0.78 | 20.4 | 0.02 | 0.000 | 445/5529 | 113/500 | 11.2 |
| `theil_sen_gaps` | 600/600 | 33654/39784 | 8.4 | 4.4 | 0.78 | 26.3 | 0.01 | 0.000 | 681/7330 | 53/500 | 14.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 115/500 (23%) | 433/5493 (8%) | 15% `level_shift` | 11.0 |
| q0.50 | 0.90 | 87/500 (17%) | 576/6345 (9%) | 15% `level_shift` | 12.5 |
| q0.45 | 0.87 | 78/500 (16%) | 590/6601 (9%) | 16% `level_shift` | 12.8 |
| q0.40 | 0.84 | 66/500 (13%) | 621/6939 (9%) | 17% `level_shift` | 13.3 |
| q0.35 (used) | 0.81 | 53/500 (11%) | 681/7330 (9%) | 17% `level_shift` | 14.0 |
| q0.30 | 0.77 | 43/500 (9%) | 758/7761 (10%) | 18% `level_shift` | 14.6 |
| q0.25 | 0.72 | 37/500 (7%) | 855/8364 (10%) | 19% `level_shift` | 15.8 |
| q0.20 | 0.67 | 23/500 (5%) | 1046/9178 (11%) | 20% `level_shift` | 17.3 |
| q0.15 | 0.61 | 10/500 (2%) | 1449/10320 (14%) | 25% `level_shift` | 19.5 |
| q0.10 | 0.52 | 6/500 (1%) | 2803/12477 (22%) | 37% `level_shift` | 22.3 |
| q0.05 | 0.38 | 0/500 (0%) | 7161/17566 (41%) | 54% `level_shift` | 30.6 |

Same origins (n = 27783): `baseline_linear_7d_gaps` 11.1 d, `baseline_delta_7d_gaps` 13.7 d, `theil_sen_gaps` 8.2 d.

Gate against `baseline_linear_7d`, `baseline_delta_7d`: **ship**.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.

## nights_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 34/600 | 58/28547 | 13.1 | 8.6 | n/a | n/a | 1.00 | 0.000 | 13/17 | 492/492 | 2.1 |
| `baseline_delta_7d` | 35/600 | 58/28547 | 12.7 | 8.5 | n/a | n/a | 1.00 | 0.000 | 13/16 | 492/492 | 2.1 |
| `baseline_linear_7d_gaps` | 588/600 | 24235/28547 | 12.2 | 7.0 | n/a | n/a | 0.02 | 0.005 | 1066/4121 | 186/492 | 9.4 |
| `baseline_delta_7d_gaps` | 587/600 | 23804/28547 | 13.6 | 8.1 | n/a | n/a | 0.06 | 0.061 | 1629/4331 | 208/492 | 9.0 |
| `theil_sen_14d` | 0/600 | 0/28547 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 492/492 | n/a |
| `theil_sen_gaps` | 586/600 | 24268/28547 | 8.6 | 4.3 | 0.78 | 26.6 | 0.01 | 0.001 | 540/5386 | 81/492 | 13.6 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 134/492 (27%) | 350/4082 (9%) | 17% `noisy_high_variance` | 11.0 |
| q0.50 | 0.90 | 108/492 (22%) | 403/4667 (9%) | 15% `level_shift` | 12.1 |
| q0.45 | 0.87 | 103/492 (21%) | 448/4854 (9%) | 16% `level_shift` | 12.7 |
| q0.40 | 0.84 | 94/492 (19%) | 499/5103 (10%) | 17% `level_shift` | 13.0 |
| q0.35 (used) | 0.81 | 81/492 (16%) | 540/5386 (10%) | 17% `level_shift` | 13.6 |
| q0.30 | 0.77 | 71/492 (14%) | 631/5727 (11%) | 18% `level_shift` | 14.1 |
| q0.25 | 0.72 | 55/492 (11%) | 712/6165 (12%) | 19% `level_shift` | 15.4 |
| q0.20 | 0.67 | 41/492 (8%) | 830/6700 (12%) | 21% `level_shift` | 17.1 |
| q0.15 | 0.61 | 28/492 (6%) | 1189/7481 (16%) | 26% `level_shift` | 19.0 |
| q0.10 | 0.52 | 17/492 (3%) | 2159/8959 (24%) | 38% `level_shift` | 22.0 |
| q0.05 | 0.38 | 6/492 (1%) | 5329/12566 (42%) | 56% `level_shift` | 30.2 |

Same origins (n = 20191): `baseline_linear_7d_gaps` 11.9 d, `baseline_delta_7d_gaps` 13.6 d, `theil_sen_gaps` 8.4 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.

## weekends_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/600 | 0/26811 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_delta_7d` | 0/600 | 0/26811 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_linear_7d_gaps` | 600/600 | 21563/26811 | 12.9 | 8.1 | n/a | n/a | 0.03 | 0.003 | 830/3564 | 186/500 | 9.0 |
| `baseline_delta_7d_gaps` | 600/600 | 21114/26811 | 13.1 | 7.6 | n/a | n/a | 0.07 | 0.049 | 1314/4107 | 171/500 | 9.9 |
| `theil_sen_14d` | 0/600 | 0/26811 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `theil_sen_gaps` | 600/600 | 21220/26811 | 7.9 | 4.1 | 0.79 | 25.2 | 0.03 | 0.000 | 380/4870 | 49/500 | 13.7 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 110/500 (22%) | 255/3693 (7%) | 18% `level_shift` | 10.5 |
| q0.50 | 0.90 | 78/500 (16%) | 302/4240 (7%) | 19% `level_shift` | 12.3 |
| q0.45 | 0.87 | 70/500 (14%) | 320/4410 (7%) | 19% `level_shift` | 12.8 |
| q0.40 | 0.84 | 59/500 (12%) | 348/4640 (8%) | 20% `level_shift` | 13.3 |
| q0.35 (used) | 0.81 | 49/500 (10%) | 380/4870 (8%) | 21% `level_shift` | 13.7 |
| q0.30 | 0.77 | 41/500 (8%) | 418/5140 (8%) | 21% `level_shift` | 14.2 |
| q0.25 | 0.72 | 27/500 (5%) | 496/5571 (9%) | 23% `level_shift` | 15.0 |
| q0.20 | 0.67 | 19/500 (4%) | 583/6116 (10%) | 24% `level_shift` | 16.8 |
| q0.15 | 0.61 | 7/500 (1%) | 806/6837 (12%) | 27% `level_shift` | 19.3 |
| q0.10 | 0.52 | 2/500 (0%) | 1681/8224 (20%) | 38% `level_shift` | 22.0 |
| q0.05 | 0.38 | 0/500 (0%) | 4584/11469 (40%) | 54% `level_shift` | 31.2 |

Same origins (n = 17442): `baseline_linear_7d_gaps` 12.7 d, `baseline_delta_7d_gaps` 13.2 d, `theil_sen_gaps` 7.7 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive: false-alert rate 0.205 (95% CI 0.157-0.259) straddles the 0.250 cap on scenario level_shift+weekends_off: run more seeds

## five_day_hole

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 600/600 | 30196/39303 | 11.3 | 6.5 | n/a | n/a | 0.13 | 0.005 | 1377/5114 | 221/500 | 9.2 |
| `baseline_delta_7d` | 600/600 | 29455/39303 | 13.9 | 8.7 | n/a | n/a | 0.17 | 0.055 | 2209/5392 | 252/500 | 8.3 |
| `baseline_linear_7d_gaps` | 600/600 | 33326/39303 | 12.3 | 6.9 | n/a | n/a | 0.03 | 0.009 | 1505/5583 | 188/500 | 9.7 |
| `baseline_delta_7d_gaps` | 600/600 | 32480/39303 | 15.5 | 9.7 | n/a | n/a | 0.09 | 0.058 | 2242/5602 | 233/500 | 8.5 |
| `theil_sen_14d` | 600/600 | 23603/39303 | 8.0 | 4.1 | 0.75 | 20.7 | 0.27 | 0.000 | 625/4485 | 216/500 | 10.3 |
| `theil_sen_gaps` | 600/600 | 33507/39303 | 10.3 | 5.7 | 0.74 | 28.4 | 0.01 | 0.004 | 699/6682 | 86/500 | 13.3 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 159/500 (32%) | 465/5048 (9%) | 19% `noisy_high_variance` | 10.5 |
| q0.50 | 0.90 | 124/500 (25%) | 549/5810 (9%) | 16% `level_shift` | 11.9 |
| q0.45 | 0.87 | 114/500 (23%) | 560/6028 (9%) | 16% `level_shift` | 12.3 |
| q0.40 | 0.84 | 100/500 (20%) | 641/6338 (10%) | 16% `level_shift` | 12.7 |
| q0.35 (used) | 0.81 | 86/500 (17%) | 699/6682 (10%) | 17% `level_shift` | 13.3 |
| q0.30 | 0.77 | 78/500 (16%) | 793/7095 (11%) | 17% `level_shift` | 14.0 |
| q0.25 | 0.72 | 55/500 (11%) | 924/7657 (12%) | 19% `level_shift` | 14.8 |
| q0.20 | 0.67 | 44/500 (9%) | 1172/8414 (14%) | 22% `level_shift` | 16.3 |
| q0.15 | 0.61 | 33/500 (7%) | 1609/9416 (17%) | 26% `level_shift` | 18.3 |
| q0.10 | 0.52 | 20/500 (4%) | 2780/11295 (25%) | 36% `level_shift` | 21.0 |
| q0.05 | 0.38 | 3/500 (1%) | 6692/16177 (41%) | 53% `level_shift` | 28.2 |

Same origins (n = 27298): `baseline_linear_7d_gaps` 11.9 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 10.1 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.675 (95% CI 0.500-0.794) > 0.1 on scenario level_shift+five_day_hole (27 of 40 no-crossing origins)
- inconclusive: inconclusive: false-crossing rate 0.098 (95% CI 0.000-0.282) straddles the 0.1 cap on scenario steady_with_bursts+five_day_hole: run more seeds
- inconclusive: inconclusive: missed-alert rate 0.172 (95% CI 0.140-0.207) straddles the 20% ceiling: run more seeds

## laptop

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/600 | 0/19190 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 485/485 | n/a |
| `baseline_delta_7d` | 0/600 | 0/19190 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 485/485 | n/a |
| `baseline_linear_7d_gaps` | 581/600 | 15208/19190 | 13.8 | 8.4 | n/a | n/a | 0.05 | 0.023 | 739/2733 | 205/485 | 9.0 |
| `baseline_delta_7d_gaps` | 581/600 | 14986/19190 | 15.6 | 9.5 | n/a | n/a | 0.09 | 0.055 | 841/2812 | 199/485 | 9.3 |
| `theil_sen_14d` | 0/600 | 0/19190 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 485/485 | n/a |
| `theil_sen_gaps` | 580/600 | 15274/19190 | 9.9 | 5.8 | 0.76 | 26.8 | 0.03 | 0.005 | 287/3312 | 106/485 | 12.8 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 184/485 (38%) | 193/2557 (8%) | 17% `level_shift` | 9.2 |
| q0.50 | 0.90 | 136/485 (28%) | 207/2885 (7%) | 17% `level_shift` | 10.6 |
| q0.45 | 0.87 | 127/485 (26%) | 220/2993 (7%) | 17% `level_shift` | 11.2 |
| q0.40 | 0.84 | 116/485 (24%) | 253/3135 (8%) | 18% `level_shift` | 11.8 |
| q0.35 (used) | 0.81 | 106/485 (22%) | 287/3312 (9%) | 19% `level_shift` | 12.8 |
| q0.30 | 0.77 | 88/485 (18%) | 319/3511 (9%) | 19% `level_shift` | 13.3 |
| q0.25 | 0.72 | 69/485 (14%) | 351/3772 (9%) | 20% `level_shift` | 14.3 |
| q0.20 | 0.67 | 53/485 (11%) | 475/4134 (11%) | 22% `level_shift` | 15.3 |
| q0.15 | 0.61 | 45/485 (9%) | 682/4614 (15%) | 26% `level_shift` | 17.0 |
| q0.10 | 0.52 | 25/485 (5%) | 1267/5575 (23%) | 36% `level_shift` | 20.5 |
| q0.05 | 0.38 | 8/485 (2%) | 3174/7815 (41%) | 52% `level_shift` | 28.8 |

Same origins (n = 12298): `baseline_linear_7d_gaps` 13.6 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 9.7 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive, point over cap: false-crossing rate 0.107 (95% CI 0.000-0.173) straddles the 0.1 cap on scenario steady_with_bursts+laptop: run more seeds
- inconclusive: inconclusive, point over cap: false-crossing rate 0.213 (95% CI 0.089-0.322) straddles the 0.1 cap on scenario level_shift+laptop: run more seeds
- inconclusive: inconclusive, point over cap: missed-alert rate 0.219 (95% CI 0.181-0.254) straddles the 20% ceiling: run more seeds

## one_a_day

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/600 | 0/8734 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 308/308 | n/a |
| `baseline_delta_7d` | 0/600 | 0/8734 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 308/308 | n/a |
| `baseline_linear_7d_gaps` | 363/600 | 5936/8734 | 12.0 | 6.5 | n/a | n/a | 0.09 | 0.033 | 389/1408 | 141/308 | 10.9 |
| `baseline_delta_7d_gaps` | 363/600 | 5937/8734 | 12.3 | 6.6 | n/a | n/a | 0.10 | 0.045 | 413/1431 | 132/308 | 10.5 |
| `theil_sen_14d` | 0/600 | 0/8734 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 308/308 | n/a |
| `theil_sen_gaps` | 360/600 | 6010/8734 | 7.2 | 3.3 | 0.79 | 20.7 | 0.05 | 0.000 | 215/1811 | 72/308 | 15.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 116/308 (38%) | 135/1365 (10%) | 19% `level_shift` | 11.0 |
| q0.50 | 0.90 | 96/308 (31%) | 168/1566 (11%) | 21% `level_shift` | 13.0 |
| q0.45 | 0.87 | 84/308 (27%) | 177/1642 (11%) | 22% `level_shift` | 13.0 |
| q0.40 | 0.84 | 80/308 (26%) | 195/1716 (11%) | 23% `level_shift` | 13.0 |
| q0.35 (used) | 0.81 | 72/308 (23%) | 215/1811 (12%) | 23% `level_shift` | 15.0 |
| q0.30 | 0.77 | 68/308 (22%) | 234/1898 (12%) | 23% `level_shift` | 15.0 |
| q0.25 | 0.72 | 56/308 (18%) | 268/2038 (13%) | 25% `level_shift` | 16.0 |
| q0.20 | 0.67 | 48/308 (16%) | 324/2189 (15%) | 28% `level_shift` | 17.0 |
| q0.15 | 0.61 | 38/308 (12%) | 431/2376 (18%) | 33% `level_shift` | 18.9 |
| q0.10 | 0.52 | 31/308 (10%) | 757/2800 (27%) | 41% `level_shift` | 22.0 |
| q0.05 | 0.38 | 17/308 (6%) | 1506/3643 (41%) | 52% `level_shift` | 29.0 |

Same origins (n = 4748): `baseline_linear_7d_gaps` 11.9 d, `baseline_delta_7d_gaps` 12.2 d, `theil_sen_gaps` 6.9 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive: false-alert rate 0.235 (95% CI 0.134-0.331) straddles the 0.250 cap on scenario level_shift+one_a_day: run more seeds
- inconclusive: inconclusive: false-alert rate 0.181 (95% CI 0.091-0.286) straddles the 0.250 cap on scenario noisy_high_variance+one_a_day: run more seeds
- inconclusive: inconclusive, point over cap: missed-alert rate 0.234 (95% CI 0.183-0.282) straddles the 20% ceiling: run more seeds

## Real snapshots

- C:\ {'snapshots': 21, 'span_days': 54.07, 'observed_days': 3.59, 'snapshots_in_window': 20, 'used_pct': 77.0, 'now': {'reason': '3.6 observed days, needs 7'}, 'origins': 48, 'answered': 0}
- D:\ {'snapshots': 21, 'span_days': 54.07, 'observed_days': 3.59, 'snapshots_in_window': 20, 'used_pct': 29.2, 'now': {'reason': '3.6 observed days, needs 7'}, 'origins': 48, 'answered': 0}
