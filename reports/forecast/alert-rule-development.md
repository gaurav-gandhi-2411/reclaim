# Forecasts on a PC that is not always on

Code `19c15d16db8102e57532e1ebef7a8aa06fb7211e`, base seed 3, 400 development seeds x 6 disks per setting. With gaps, a forecast is asked for at a snapshot, about once a day. Lowest alert quantile within 22.5% false alerts here: q0.50. MAE is over each forecaster's own answers; the common-support line compares them on the same origins. Baselines have no interval, so coverage is n/a.

## always_on

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 2400/2400 | 134429/158468 | 11.3 | 6.4 | n/a | n/a | 0.01 | 0.003 | 5378/22527 | 683/2000 | 9.7 |
| `baseline_delta_7d` | 2400/2400 | 131207/158468 | 13.5 | 8.0 | n/a | n/a | 0.07 | 0.062 | 9442/24137 | 801/2000 | 8.8 |
| `baseline_linear_7d_gaps` | 2400/2400 | 134437/158468 | 11.3 | 6.4 | n/a | n/a | 0.01 | 0.003 | 5378/22527 | 683/2000 | 9.7 |
| `baseline_delta_7d_gaps` | 2400/2400 | 131215/158468 | 13.5 | 8.0 | n/a | n/a | 0.07 | 0.062 | 9444/24139 | 801/2000 | 8.8 |
| `theil_sen_14d` | 2400/2400 | 119316/158468 | 7.8 | 4.0 | 0.78 | 20.1 | 0.02 | 0.000 | 2174/22470 | 441/2000 | 11.2 |
| `theil_sen_gaps` | 2400/2400 | 133819/158468 | 8.4 | 4.5 | 0.78 | 26.7 | 0.01 | 0.001 | 3106/29035 | 227/2000 | 13.7 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 441/2000 (22%) | 2129/22329 (10%) | 18.5% `level_shift` | 11.0 |
| q0.50 | 0.91 | 344/2000 (17%) | 2540/25228 (10%) | 19.7% `level_shift` | 12.3 |
| q0.45 | 0.89 | 307/2000 (15%) | 2679/26264 (10%) | 20.1% `level_shift` | 12.7 |
| q0.40 | 0.85 | 273/2000 (14%) | 2900/27572 (11%) | 20.7% `level_shift` | 13.2 |
| q0.35 (used) | 0.82 | 227/2000 (11%) | 3106/29035 (11%) | 21.1% `level_shift` | 13.7 |
| q0.30 | 0.78 | 187/2000 (9%) | 3408/30771 (11%) | 21.7% `level_shift` | 14.3 |
| q0.25 | 0.74 | 135/2000 (7%) | 3762/33042 (11%) | 22.5% `level_shift` | 15.3 |
| q0.20 | 0.69 | 97/2000 (5%) | 4357/36149 (12%) | 23.6% `level_shift` | 16.8 |
| q0.15 | 0.63 | 63/2000 (3%) | 5459/40172 (14%) | 26.2% `level_shift` | 18.7 |
| q0.10 | 0.54 | 29/2000 (1%) | 9639/47806 (20%) | 36.0% `level_shift` | 21.3 |
| q0.05 | 0.40 | 1/2000 (0%) | 25785/67031 (38%) | 53.0% `level_shift` | 28.8 |

Same origins (n = 110317): `baseline_linear_7d_gaps` 11.0 d, `baseline_delta_7d_gaps` 13.6 d, `theil_sen_gaps` 8.2 d.

Gate against `baseline_linear_7d`, `baseline_delta_7d`: **inconclusive**.
- inconclusive: inconclusive, point over cap: false-crossing rate 0.175 (95% CI 0.000-0.385) straddles the 0.1 cap on scenario steady_with_bursts: run more seeds
- inconclusive: inconclusive, point over cap: false-crossing rate 0.342 (95% CI 0.048-0.577) straddles the 0.1 cap on scenario level_shift: run more seeds

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive, point over cap: false-crossing rate 0.175 (95% CI 0.000-0.385) straddles the 0.1 cap on scenario steady_with_bursts: run more seeds
- inconclusive: inconclusive, point over cap: false-crossing rate 0.342 (95% CI 0.048-0.577) straddles the 0.1 cap on scenario level_shift: run more seeds

## nights_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 193/2400 | 310/158730 | 11.4 | 6.0 | n/a | n/a | 1.00 | 0.000 | 43/49 | 2000/2000 | 1.1 |
| `baseline_delta_7d` | 197/2400 | 298/158730 | 11.7 | 6.6 | n/a | n/a | 1.00 | 0.000 | 42/48 | 2000/2000 | 1.1 |
| `baseline_linear_7d_gaps` | 2400/2400 | 136781/158730 | 12.0 | 6.8 | n/a | n/a | 0.02 | 0.010 | 6303/23436 | 679/2000 | 9.8 |
| `baseline_delta_7d_gaps` | 2400/2400 | 133710/158730 | 13.5 | 8.1 | n/a | n/a | 0.06 | 0.063 | 9800/25082 | 764/2000 | 9.2 |
| `theil_sen_14d` | 0/2400 | 0/158730 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 136386/158730 | 8.5 | 4.3 | 0.78 | 27.0 | 0.01 | 0.001 | 3336/29542 | 225/2000 | 14.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 396/2000 (20%) | 2242/22935 (10%) | 17.5% `level_shift` | 11.2 |
| q0.50 | 0.91 | 307/2000 (15%) | 2712/25896 (10%) | 19.0% `level_shift` | 12.7 |
| q0.45 | 0.89 | 282/2000 (14%) | 2860/26892 (11%) | 19.5% `level_shift` | 13.0 |
| q0.40 | 0.85 | 254/2000 (13%) | 3074/28100 (11%) | 20.1% `level_shift` | 13.7 |
| q0.35 (used) | 0.82 | 225/2000 (11%) | 3336/29542 (11%) | 20.5% `level_shift` | 14.0 |
| q0.30 | 0.78 | 202/2000 (10%) | 3686/31258 (12%) | 21.3% `level_shift` | 14.7 |
| q0.25 | 0.74 | 162/2000 (8%) | 4151/33578 (12%) | 22.2% `level_shift` | 15.6 |
| q0.20 | 0.69 | 121/2000 (6%) | 4805/36656 (13%) | 23.5% `level_shift` | 17.0 |
| q0.15 | 0.63 | 80/2000 (4%) | 6240/40650 (15%) | 26.9% `level_shift` | 19.0 |
| q0.10 | 0.54 | 39/2000 (2%) | 10760/48177 (22%) | 36.6% `level_shift` | 21.7 |
| q0.05 | 0.40 | 5/2000 (0%) | 27158/67600 (40%) | 53.4% `level_shift` | 29.2 |

Same origins (n = 112512): `baseline_linear_7d_gaps` 11.7 d, `baseline_delta_7d_gaps` 13.5 d, `theil_sen_gaps` 8.3 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.362 (95% CI 0.196-0.550) > 0.1 on scenario level_shift+nights_off (21 of 58 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.202 (95% CI 0.048-0.390) straddles the 0.1 cap on scenario steady_with_bursts+nights_off: run more seeds

## weekends_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/114151 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/114151 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 91817/114151 | 12.7 | 7.8 | n/a | n/a | 0.03 | 0.005 | 4002/15975 | 698/2000 | 9.3 |
| `baseline_delta_7d_gaps` | 2400/2400 | 89760/114151 | 13.5 | 7.9 | n/a | n/a | 0.07 | 0.055 | 5652/17222 | 694/2000 | 9.0 |
| `theil_sen_14d` | 0/2400 | 0/114151 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 90778/114151 | 7.8 | 3.9 | 0.78 | 25.5 | 0.03 | 0.000 | 1837/20951 | 218/2000 | 13.8 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 416/2000 (21%) | 1232/16330 (8%) | 20.0% `level_shift` | 10.7 |
| q0.50 | 0.91 | 329/2000 (16%) | 1503/18321 (8%) | 21.4% `level_shift` | 11.7 |
| q0.45 | 0.89 | 292/2000 (15%) | 1597/19022 (8%) | 22.0% `level_shift` | 12.3 |
| q0.40 | 0.85 | 246/2000 (12%) | 1703/19920 (9%) | 22.4% `level_shift` | 13.2 |
| q0.35 (used) | 0.82 | 218/2000 (11%) | 1837/20951 (9%) | 22.9% `level_shift` | 13.8 |
| q0.30 | 0.78 | 175/2000 (9%) | 2037/22211 (9%) | 23.8% `level_shift` | 14.3 |
| q0.25 | 0.74 | 114/2000 (6%) | 2312/23804 (10%) | 24.7% `level_shift` | 15.0 |
| q0.20 | 0.69 | 71/2000 (4%) | 2670/25941 (10%) | 25.9% `level_shift` | 16.5 |
| q0.15 | 0.63 | 50/2000 (2%) | 3488/28709 (12%) | 28.5% `level_shift` | 18.3 |
| q0.10 | 0.54 | 12/2000 (1%) | 6591/34062 (19%) | 36.7% `level_shift` | 21.3 |
| q0.05 | 0.40 | 0/2000 (0%) | 18040/47290 (38%) | 52.2% `level_shift` | 29.7 |

Same origins (n = 74033): `baseline_linear_7d_gaps` 12.4 d, `baseline_delta_7d_gaps` 13.6 d, `theil_sen_gaps` 7.6 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive: false-crossing rate 0.100 (95% CI 0.000-0.213) straddles the 0.1 cap on scenario steady_with_bursts+weekends_off: run more seeds
- inconclusive: inconclusive: false-crossing rate 0.069 (95% CI 0.000-0.150) straddles the 0.1 cap on scenario level_shift+weekends_off: run more seeds
- inconclusive: inconclusive: false-alert rate 0.229 (95% CI 0.203-0.253) straddles the 0.250 cap on scenario level_shift+weekends_off: run more seeds

## five_day_hole

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 2400/2400 | 121905/156794 | 11.3 | 6.5 | n/a | n/a | 0.13 | 0.009 | 5435/20706 | 841/2000 | 9.2 |
| `baseline_delta_7d` | 2400/2400 | 118916/156794 | 13.9 | 8.7 | n/a | n/a | 0.18 | 0.063 | 8850/22042 | 944/2000 | 8.3 |
| `baseline_linear_7d_gaps` | 2400/2400 | 134734/156794 | 12.3 | 6.9 | n/a | n/a | 0.04 | 0.013 | 6331/22660 | 748/2000 | 9.3 |
| `baseline_delta_7d_gaps` | 2400/2400 | 131253/156794 | 15.5 | 9.7 | n/a | n/a | 0.09 | 0.066 | 9144/22959 | 888/2000 | 8.3 |
| `theil_sen_14d` | 2400/2400 | 94619/156794 | 7.9 | 4.0 | 0.76 | 20.7 | 0.27 | 0.000 | 2503/17994 | 857/2000 | 10.3 |
| `theil_sen_gaps` | 2400/2400 | 135348/156794 | 10.4 | 5.8 | 0.73 | 29.1 | 0.02 | 0.005 | 3197/26405 | 373/2000 | 13.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 627/2000 (31%) | 2115/20485 (10%) | 17.1% `level_shift` | 10.3 |
| q0.50 | 0.91 | 525/2000 (26%) | 2550/23061 (11%) | 18.5% `level_shift` | 11.7 |
| q0.45 | 0.89 | 480/2000 (24%) | 2703/23975 (11%) | 19.2% `level_shift` | 12.2 |
| q0.40 | 0.85 | 422/2000 (21%) | 2889/25120 (12%) | 19.7% `level_shift` | 12.7 |
| q0.35 (used) | 0.82 | 373/2000 (19%) | 3197/26405 (12%) | 20.4% `level_shift` | 13.0 |
| q0.30 | 0.78 | 318/2000 (16%) | 3567/28040 (13%) | 21.3% `level_shift` | 13.7 |
| q0.25 | 0.74 | 248/2000 (12%) | 4015/30094 (13%) | 22.5% `level_shift` | 14.2 |
| q0.20 | 0.69 | 179/2000 (9%) | 4845/32985 (15%) | 24.0% `level_shift` | 15.2 |
| q0.15 | 0.63 | 129/2000 (6%) | 6316/36744 (17%) | 27.5% `level_shift` | 17.3 |
| q0.10 | 0.54 | 72/2000 (4%) | 10353/43666 (24%) | 36.3% `level_shift` | 20.0 |
| q0.05 | 0.40 | 10/2000 (0%) | 24834/62489 (40%) | 52.2% `level_shift` | 27.1 |

Same origins (n = 110189): `baseline_linear_7d_gaps` 11.9 d, `baseline_delta_7d_gaps` 15.4 d, `theil_sen_gaps` 10.1 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.812 (95% CI 0.737-0.880) > 0.1 on scenario level_shift+five_day_hole (168 of 207 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.144 (95% CI 0.054-0.251) straddles the 0.1 cap on scenario steady_with_bursts+five_day_hole: run more seeds
- inconclusive: inconclusive: missed-alert rate 0.186 (95% CI 0.170-0.202) straddles the 20% ceiling: run more seeds

## laptop

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/114896 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 1999/1999 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/114896 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 1999/1999 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 90721/114896 | 14.1 | 8.5 | n/a | n/a | 0.06 | 0.023 | 5415/17000 | 753/1999 | 9.2 |
| `baseline_delta_7d_gaps` | 2400/2400 | 89542/114896 | 15.6 | 9.5 | n/a | n/a | 0.09 | 0.051 | 5984/16771 | 819/1999 | 9.0 |
| `theil_sen_14d` | 0/2400 | 0/114896 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 1999/1999 | n/a |
| `theil_sen_gaps` | 2400/2400 | 91156/114896 | 9.6 | 5.6 | 0.76 | 27.3 | 0.03 | 0.003 | 1912/19750 | 243/1999 | 13.1 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 470/1999 (24%) | 1267/15617 (8%) | 20.2% `level_shift` | 10.3 |
| q0.50 | 0.91 | 349/1999 (17%) | 1490/17468 (9%) | 21.6% `level_shift` | 11.3 |
| q0.45 | 0.89 | 319/1999 (16%) | 1623/18090 (9%) | 22.2% `level_shift` | 11.8 |
| q0.40 | 0.85 | 281/1999 (14%) | 1746/18865 (9%) | 22.8% `level_shift` | 12.3 |
| q0.35 (used) | 0.82 | 243/1999 (12%) | 1912/19750 (10%) | 23.1% `level_shift` | 13.1 |
| q0.30 | 0.78 | 212/1999 (11%) | 2209/20889 (11%) | 24.1% `level_shift` | 13.8 |
| q0.25 | 0.74 | 176/1999 (9%) | 2545/22351 (11%) | 25.2% `level_shift` | 14.3 |
| q0.20 | 0.69 | 134/1999 (7%) | 3228/24355 (13%) | 27.1% `level_shift` | 15.5 |
| q0.15 | 0.63 | 85/1999 (4%) | 4319/26985 (16%) | 30.5% `level_shift` | 17.3 |
| q0.10 | 0.54 | 40/1999 (2%) | 7133/31955 (22%) | 37.6% `level_shift` | 20.3 |
| q0.05 | 0.40 | 6/1999 (0%) | 17314/44598 (39%) | 51.6% `level_shift` | 28.0 |

Same origins (n = 72818): `baseline_linear_7d_gaps` 13.8 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 9.4 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.273 (95% CI 0.199-0.344) > 0.1 on scenario level_shift+laptop (59 of 216 no-crossing origins)
- inconclusive: inconclusive: false-crossing rate 0.084 (95% CI 0.028-0.130) straddles the 0.1 cap on scenario steady_with_bursts+laptop: run more seeds
- inconclusive: inconclusive: false-alert rate 0.231 (95% CI 0.204-0.258) straddles the 0.250 cap on scenario level_shift+laptop: run more seeds

## one_a_day

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/159313 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/159313 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 111139/159313 | 12.3 | 6.7 | n/a | n/a | 0.07 | 0.029 | 9800/26327 | 700/2000 | 10.0 |
| `baseline_delta_7d_gaps` | 2400/2400 | 110227/159313 | 12.2 | 6.7 | n/a | n/a | 0.08 | 0.039 | 10090/26641 | 623/2000 | 10.0 |
| `theil_sen_14d` | 0/2400 | 0/159313 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 111599/159313 | 7.1 | 3.3 | 0.80 | 21.8 | 0.04 | 0.000 | 3553/32318 | 133/2000 | 15.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 242/2000 (12%) | 2483/25802 (10%) | 21.1% `level_shift` | 13.0 |
| q0.50 | 0.91 | 189/2000 (9%) | 2871/28649 (10%) | 22.2% `level_shift` | 14.0 |
| q0.45 | 0.89 | 170/2000 (8%) | 3059/29646 (10%) | 22.5% `level_shift` | 14.0 |
| q0.40 | 0.85 | 150/2000 (8%) | 3268/30886 (11%) | 23.0% `level_shift` | 15.0 |
| q0.35 (used) | 0.82 | 133/2000 (7%) | 3553/32318 (11%) | 23.6% `level_shift` | 15.0 |
| q0.30 | 0.78 | 118/2000 (6%) | 3891/33965 (11%) | 24.2% `level_shift` | 16.0 |
| q0.25 | 0.74 | 99/2000 (5%) | 4505/36154 (12%) | 25.3% `level_shift` | 17.0 |
| q0.20 | 0.69 | 74/2000 (4%) | 5558/39033 (14%) | 27.5% `level_shift` | 18.0 |
| q0.15 | 0.63 | 55/2000 (3%) | 7449/42782 (17%) | 31.1% `level_shift` | 20.0 |
| q0.10 | 0.54 | 21/2000 (1%) | 12193/49646 (25%) | 38.4% `level_shift` | 23.0 |
| q0.05 | 0.40 | 3/2000 (0%) | 26269/65675 (40%) | 50.6% `level_shift` | 30.0 |

Same origins (n = 89604): `baseline_linear_7d_gaps` 12.2 d, `baseline_delta_7d_gaps` 12.2 d, `theil_sen_gaps` 6.7 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive: false-alert rate 0.236 (95% CI 0.213-0.259) straddles the 0.250 cap on scenario level_shift+one_a_day: run more seeds
