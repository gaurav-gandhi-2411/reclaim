# Forecasts on a PC that is not always on

Code `1f0268020cbfb53987352752e29fb0c6f7dedba7`, base seed 3, 400 development seeds x 6 disks per setting. With gaps, a forecast is asked for at a snapshot, about once a day. Lowest alert quantile within 22.5% false alerts here: q0.45. MAE is over each forecaster's own answers; the common-support line compares them on the same origins. Baselines have no interval, so coverage is n/a.

## always_on

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 2400/2400 | 134429/158468 | 11.3 | 6.4 | n/a | n/a | 0.01 | 0.003 | 5378/22527 | 683/2000 | 9.7 |
| `baseline_delta_7d` | 2400/2400 | 131207/158468 | 13.5 | 8.0 | n/a | n/a | 0.07 | 0.062 | 9442/24137 | 801/2000 | 8.8 |
| `baseline_linear_7d_gaps` | 2400/2400 | 134437/158468 | 11.3 | 6.4 | n/a | n/a | 0.01 | 0.003 | 5378/22527 | 683/2000 | 9.7 |
| `baseline_delta_7d_gaps` | 2400/2400 | 131215/158468 | 13.5 | 8.0 | n/a | n/a | 0.07 | 0.062 | 9444/24139 | 801/2000 | 8.8 |
| `theil_sen_14d` | 2400/2400 | 119316/158468 | 7.8 | 4.0 | 0.78 | 20.1 | 0.02 | 0.000 | 2174/22470 | 441/2000 | 11.2 |
| `theil_sen_gaps` | 2400/2400 | 136694/158468 | 8.0 | 4.2 | 0.78 | 25.7 | 0.00 | 0.001 | 2244/24744 | 352/2000 | 12.2 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 441/2000 (22%) | 1867/22067 (8%) | 15.0% `level_shift` | 11.0 |
| q0.50 (used) | 0.92 | 352/2000 (18%) | 2244/24744 (9%) | 16.3% `level_shift` | 12.2 |
| q0.45 | 0.89 | 310/2000 (16%) | 2327/25734 (9%) | 16.5% `level_shift` | 12.5 |
| q0.40 | 0.86 | 284/2000 (14%) | 2557/27004 (9%) | 17.2% `level_shift` | 13.0 |
| q0.35 | 0.83 | 241/2000 (12%) | 2772/28421 (10%) | 17.6% `level_shift` | 13.7 |
| q0.30 | 0.79 | 191/2000 (10%) | 3026/30200 (10%) | 18.4% `level_shift` | 14.2 |
| q0.25 | 0.74 | 139/2000 (7%) | 3354/32445 (10%) | 19.2% `level_shift` | 15.2 |
| q0.20 | 0.69 | 99/2000 (5%) | 3911/35416 (11%) | 20.3% `level_shift` | 16.7 |
| q0.15 | 0.63 | 65/2000 (3%) | 4958/39529 (13%) | 23.1% `level_shift` | 18.7 |
| q0.10 | 0.55 | 30/2000 (2%) | 8916/47006 (19%) | 33.4% `level_shift` | 21.3 |
| q0.05 | 0.41 | 1/2000 (0%) | 25215/66447 (38%) | 53.4% `level_shift` | 29.3 |

Same origins (n = 111735): `baseline_linear_7d_gaps` 10.9 d, `baseline_delta_7d_gaps` 13.5 d, `theil_sen_gaps` 8.0 d.

Gate against `baseline_linear_7d`, `baseline_delta_7d`: **fail**.
- failed: false-crossing rate 0.421 (95% CI 0.185-0.608) > 0.1 on scenario level_shift (16 of 38 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.193 (95% CI 0.000-0.414) straddles the 0.1 cap on scenario steady_with_bursts: run more seeds

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.421 (95% CI 0.185-0.608) > 0.1 on scenario level_shift (16 of 38 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.193 (95% CI 0.000-0.414) straddles the 0.1 cap on scenario steady_with_bursts: run more seeds

## nights_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 193/2400 | 310/158730 | 11.4 | 6.0 | n/a | n/a | 1.00 | 0.000 | 43/49 | 2000/2000 | 1.1 |
| `baseline_delta_7d` | 197/2400 | 298/158730 | 11.7 | 6.6 | n/a | n/a | 1.00 | 0.000 | 42/48 | 2000/2000 | 1.1 |
| `baseline_linear_7d_gaps` | 2400/2400 | 136781/158730 | 12.0 | 6.8 | n/a | n/a | 0.02 | 0.010 | 6303/23436 | 679/2000 | 9.8 |
| `baseline_delta_7d_gaps` | 2400/2400 | 133710/158730 | 13.5 | 8.1 | n/a | n/a | 0.06 | 0.063 | 9800/25082 | 764/2000 | 9.2 |
| `theil_sen_14d` | 0/2400 | 0/158730 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 139144/158730 | 8.2 | 4.1 | 0.79 | 25.9 | 0.00 | 0.001 | 2407/25427 | 311/2000 | 12.7 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 396/2000 (20%) | 2031/22724 (9%) | 14.6% `level_shift` | 11.2 |
| q0.50 (used) | 0.92 | 311/2000 (16%) | 2407/25427 (9%) | 16.0% `level_shift` | 12.7 |
| q0.45 | 0.89 | 289/2000 (14%) | 2565/26393 (10%) | 16.5% `level_shift` | 13.0 |
| q0.40 | 0.86 | 261/2000 (13%) | 2762/27601 (10%) | 17.2% `level_shift` | 13.4 |
| q0.35 | 0.83 | 231/2000 (12%) | 3010/29003 (10%) | 17.7% `level_shift` | 13.9 |
| q0.30 | 0.79 | 204/2000 (10%) | 3331/30726 (11%) | 18.3% `level_shift` | 14.7 |
| q0.25 | 0.74 | 166/2000 (8%) | 3782/33043 (11%) | 19.3% `level_shift` | 15.4 |
| q0.20 | 0.69 | 126/2000 (6%) | 4371/36022 (12%) | 20.7% `level_shift` | 17.0 |
| q0.15 | 0.63 | 83/2000 (4%) | 5762/40083 (14%) | 24.3% `level_shift` | 19.0 |
| q0.10 | 0.55 | 42/2000 (2%) | 10124/47418 (21%) | 34.7% `level_shift` | 21.7 |
| q0.05 | 0.41 | 7/2000 (0%) | 26683/67037 (40%) | 54.0% `level_shift` | 29.8 |

Same origins (n = 113855): `baseline_linear_7d_gaps` 11.7 d, `baseline_delta_7d_gaps` 13.5 d, `theil_sen_gaps` 8.1 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.466 (95% CI 0.319-0.638) > 0.1 on scenario level_shift+nights_off (27 of 58 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.202 (95% CI 0.048-0.390) straddles the 0.1 cap on scenario steady_with_bursts+nights_off: run more seeds

## weekends_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/114151 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/114151 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 91817/114151 | 12.7 | 7.8 | n/a | n/a | 0.03 | 0.005 | 4002/15975 | 698/2000 | 9.3 |
| `baseline_delta_7d_gaps` | 2400/2400 | 89760/114151 | 13.5 | 7.9 | n/a | n/a | 0.07 | 0.055 | 5652/17222 | 694/2000 | 9.0 |
| `theil_sen_14d` | 0/2400 | 0/114151 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 92837/114151 | 7.5 | 3.8 | 0.79 | 24.5 | 0.01 | 0.000 | 1285/18027 | 330/2000 | 11.7 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 415/2000 (21%) | 1074/16204 (7%) | 16.8% `level_shift` | 10.7 |
| q0.50 (used) | 0.92 | 330/2000 (16%) | 1285/18027 (7%) | 17.9% `level_shift` | 11.7 |
| q0.45 | 0.89 | 303/2000 (15%) | 1383/18693 (7%) | 18.4% `level_shift` | 12.3 |
| q0.40 | 0.86 | 251/2000 (13%) | 1459/19561 (7%) | 18.9% `level_shift` | 13.0 |
| q0.35 | 0.83 | 226/2000 (11%) | 1584/20585 (8%) | 19.3% `level_shift` | 13.7 |
| q0.30 | 0.79 | 185/2000 (9%) | 1775/21849 (8%) | 20.2% `level_shift` | 14.3 |
| q0.25 | 0.74 | 122/2000 (6%) | 2041/23452 (9%) | 21.1% `level_shift` | 15.0 |
| q0.20 | 0.69 | 76/2000 (4%) | 2366/25555 (9%) | 22.3% `level_shift` | 16.5 |
| q0.15 | 0.63 | 49/2000 (2%) | 3146/28371 (11%) | 25.0% `level_shift` | 18.2 |
| q0.10 | 0.55 | 14/2000 (1%) | 6130/33653 (18%) | 34.0% `level_shift` | 21.5 |
| q0.05 | 0.41 | 0/2000 (0%) | 17748/47128 (38%) | 52.5% `level_shift` | 29.8 |

Same origins (n = 75604): `baseline_linear_7d_gaps` 12.3 d, `baseline_delta_7d_gaps` 13.5 d, `theil_sen_gaps` 7.4 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive: false-crossing rate 0.100 (95% CI 0.000-0.213) straddles the 0.1 cap on scenario steady_with_bursts+weekends_off: run more seeds
- inconclusive: inconclusive: false-crossing rate 0.069 (95% CI 0.000-0.150) straddles the 0.1 cap on scenario level_shift+weekends_off: run more seeds

## five_day_hole

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 2400/2400 | 121905/156794 | 11.3 | 6.5 | n/a | n/a | 0.13 | 0.009 | 5435/20706 | 841/2000 | 9.2 |
| `baseline_delta_7d` | 2400/2400 | 118916/156794 | 13.9 | 8.7 | n/a | n/a | 0.18 | 0.063 | 8850/22042 | 944/2000 | 8.3 |
| `baseline_linear_7d_gaps` | 2400/2400 | 134734/156794 | 12.3 | 6.9 | n/a | n/a | 0.04 | 0.013 | 6331/22660 | 748/2000 | 9.3 |
| `baseline_delta_7d_gaps` | 2400/2400 | 131253/156794 | 15.5 | 9.7 | n/a | n/a | 0.09 | 0.066 | 9144/22959 | 888/2000 | 8.3 |
| `theil_sen_14d` | 2400/2400 | 94619/156794 | 7.9 | 4.0 | 0.76 | 20.7 | 0.27 | 0.000 | 2503/17994 | 857/2000 | 10.3 |
| `theil_sen_gaps` | 2400/2400 | 138187/156794 | 10.1 | 5.6 | 0.74 | 27.8 | 0.01 | 0.006 | 2264/22632 | 529/2000 | 11.7 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 625/2000 (31%) | 1904/20289 (9%) | 13.9% `level_shift` | 10.3 |
| q0.50 (used) | 0.92 | 529/2000 (26%) | 2264/22632 (10%) | 15.2% `level_shift` | 11.7 |
| q0.45 | 0.89 | 488/2000 (24%) | 2396/23513 (10%) | 15.7% `level_shift` | 12.0 |
| q0.40 | 0.86 | 433/2000 (22%) | 2608/24673 (11%) | 16.5% `level_shift` | 12.5 |
| q0.35 | 0.83 | 387/2000 (19%) | 2839/25859 (11%) | 17.0% `level_shift` | 13.0 |
| q0.30 | 0.79 | 325/2000 (16%) | 3215/27548 (12%) | 18.0% `level_shift` | 13.5 |
| q0.25 | 0.74 | 256/2000 (13%) | 3661/29580 (12%) | 19.5% `level_shift` | 14.2 |
| q0.20 | 0.69 | 185/2000 (9%) | 4403/32382 (14%) | 21.1% `level_shift` | 15.2 |
| q0.15 | 0.63 | 131/2000 (7%) | 5846/36156 (16%) | 24.6% `level_shift` | 17.2 |
| q0.10 | 0.55 | 73/2000 (4%) | 9806/42972 (23%) | 34.3% `level_shift` | 20.2 |
| q0.05 | 0.41 | 11/2000 (1%) | 24168/61690 (39%) | 52.3% `level_shift` | 27.5 |

Same origins (n = 111711): `baseline_linear_7d_gaps` 11.9 d, `baseline_delta_7d_gaps` 15.4 d, `theil_sen_gaps` 10.0 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.913 (95% CI 0.855-0.964) > 0.1 on scenario level_shift+five_day_hole (189 of 207 no-crossing origins)
- failed: missed-alert rate 0.265 (95% CI 0.246-0.283) > the 20% ceiling (529 of 2000 crossings missed), whatever the baselines miss
- inconclusive: inconclusive, point over cap: false-crossing rate 0.157 (95% CI 0.060-0.276) straddles the 0.1 cap on scenario steady_with_bursts+five_day_hole: run more seeds

## laptop

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/114896 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 1999/1999 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/114896 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 1999/1999 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 90721/114896 | 14.1 | 8.5 | n/a | n/a | 0.06 | 0.023 | 5415/17000 | 753/1999 | 9.2 |
| `baseline_delta_7d_gaps` | 2400/2400 | 89542/114896 | 15.6 | 9.5 | n/a | n/a | 0.09 | 0.051 | 5984/16771 | 819/1999 | 9.0 |
| `theil_sen_14d` | 0/2400 | 0/114896 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 1999/1999 | n/a |
| `theil_sen_gaps` | 2400/2400 | 93411/114896 | 9.2 | 5.5 | 0.76 | 26.0 | 0.01 | 0.004 | 1515/17625 | 345/1999 | 11.4 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 452/1999 (23%) | 1296/15868 (8%) | 16.9% `level_shift` | 10.3 |
| q0.50 (used) | 0.92 | 345/1999 (17%) | 1515/17625 (9%) | 18.3% `level_shift` | 11.4 |
| q0.45 | 0.89 | 309/1999 (15%) | 1596/18223 (9%) | 18.6% `level_shift` | 11.9 |
| q0.40 | 0.86 | 272/1999 (14%) | 1739/19009 (9%) | 19.4% `level_shift` | 12.6 |
| q0.35 | 0.83 | 241/1999 (12%) | 1912/19874 (10%) | 19.9% `level_shift` | 13.2 |
| q0.30 | 0.79 | 212/1999 (11%) | 2193/21065 (10%) | 20.8% `level_shift` | 14.0 |
| q0.25 | 0.74 | 178/1999 (9%) | 2561/22538 (11%) | 22.2% `level_shift` | 14.5 |
| q0.20 | 0.69 | 132/1999 (7%) | 3202/24498 (13%) | 24.1% `level_shift` | 16.0 |
| q0.15 | 0.63 | 87/1999 (4%) | 4316/27184 (16%) | 27.6% `level_shift` | 17.5 |
| q0.10 | 0.55 | 40/1999 (2%) | 7099/32044 (22%) | 35.2% `level_shift` | 20.8 |
| q0.05 | 0.41 | 7/1999 (0%) | 17344/44774 (39%) | 51.8% `level_shift` | 29.0 |

Same origins (n = 74611): `baseline_linear_7d_gaps` 13.7 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 9.2 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.296 (95% CI 0.227-0.363) > 0.1 on scenario level_shift+laptop (64 of 216 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.117 (95% CI 0.037-0.183) straddles the 0.1 cap on scenario steady_with_bursts+laptop: run more seeds

## one_a_day

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/159313 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/159313 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 111139/159313 | 12.3 | 6.7 | n/a | n/a | 0.07 | 0.029 | 9800/26327 | 700/2000 | 10.0 |
| `baseline_delta_7d_gaps` | 2400/2400 | 110227/159313 | 12.2 | 6.7 | n/a | n/a | 0.08 | 0.039 | 10090/26641 | 623/2000 | 10.0 |
| `theil_sen_14d` | 0/2400 | 0/159313 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 111599/159313 | 7.1 | 3.3 | 0.79 | 20.5 | 0.04 | 0.000 | 2845/28463 | 190/2000 | 14.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 242/2000 (12%) | 2483/25802 (10%) | 21.1% `level_shift` | 13.0 |
| q0.50 (used) | 0.92 | 190/2000 (10%) | 2845/28463 (10%) | 22.1% `level_shift` | 14.0 |
| q0.45 | 0.89 | 173/2000 (9%) | 2994/29395 (10%) | 22.4% `level_shift` | 14.0 |
| q0.40 | 0.86 | 152/2000 (8%) | 3216/30660 (10%) | 23.0% `level_shift` | 15.0 |
| q0.35 | 0.83 | 137/2000 (7%) | 3492/32031 (11%) | 23.5% `level_shift` | 15.0 |
| q0.30 | 0.79 | 121/2000 (6%) | 3861/33735 (11%) | 24.2% `level_shift` | 16.0 |
| q0.25 | 0.74 | 103/2000 (5%) | 4434/35894 (12%) | 25.2% `level_shift` | 17.0 |
| q0.20 | 0.69 | 78/2000 (4%) | 5425/38704 (14%) | 27.2% `level_shift` | 18.0 |
| q0.15 | 0.63 | 56/2000 (3%) | 7240/42446 (17%) | 30.7% `level_shift` | 20.0 |
| q0.10 | 0.55 | 23/2000 (1%) | 11786/49114 (24%) | 37.8% `level_shift` | 23.0 |
| q0.05 | 0.41 | 3/2000 (0%) | 25512/64860 (39%) | 50.2% `level_shift` | 30.0 |

Same origins (n = 89604): `baseline_linear_7d_gaps` 12.2 d, `baseline_delta_7d_gaps` 12.2 d, `theil_sen_gaps` 6.7 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.
