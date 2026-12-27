# Forecasts on a PC that is not always on

Code `310706c523016c0942f96a9b99c451d353ec3f6b`, base seed 4674771530008508333, 400 held-out seeds x 6 disks per setting. With gaps, a forecast is asked for at a snapshot, about once a day. Lowest alert quantile within 22.5% false alerts here: q0.30. MAE is over each forecaster's own answers; the common-support line compares them on the same origins. Baselines have no interval, so coverage is n/a.

## always_on

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 2400/2400 | 133038/156934 | 11.1 | 6.2 | n/a | n/a | 0.01 | 0.003 | 5343/22816 | 657/2000 | 9.7 |
| `baseline_delta_7d` | 2400/2400 | 129751/156934 | 13.4 | 7.8 | n/a | n/a | 0.06 | 0.061 | 9311/24258 | 783/2000 | 9.0 |
| `baseline_linear_7d_gaps` | 2400/2400 | 133054/156934 | 11.1 | 6.2 | n/a | n/a | 0.01 | 0.003 | 5341/22826 | 657/2000 | 9.7 |
| `baseline_delta_7d_gaps` | 2400/2400 | 129767/156934 | 13.4 | 7.8 | n/a | n/a | 0.06 | 0.061 | 9309/24266 | 783/2000 | 9.0 |
| `theil_sen_14d` | 2400/2400 | 117989/156934 | 7.7 | 3.8 | 0.78 | 19.8 | 0.02 | 0.000 | 2033/22657 | 429/2000 | 11.2 |
| `theil_sen_gaps` | 2400/2400 | 132385/156934 | 8.2 | 4.3 | 0.78 | 26.4 | 0.01 | 0.001 | 2438/26406 | 316/2000 | 12.8 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 438/2000 (22%) | 1980/22544 (9%) | 15.4% `level_shift` | 11.2 |
| q0.50 | 0.91 | 348/2000 (17%) | 2282/25372 (9%) | 16.5% `level_shift` | 12.3 |
| q0.45 (used) | 0.89 | 316/2000 (16%) | 2438/26406 (9%) | 16.8% `level_shift` | 12.8 |
| q0.40 | 0.85 | 280/2000 (14%) | 2590/27679 (9%) | 17.3% `level_shift` | 13.3 |
| q0.35 | 0.82 | 240/2000 (12%) | 2793/29048 (10%) | 17.8% `level_shift` | 13.8 |
| q0.30 | 0.78 | 179/2000 (9%) | 3051/30844 (10%) | 18.6% `level_shift` | 14.5 |
| q0.25 | 0.74 | 130/2000 (6%) | 3457/33125 (10%) | 19.5% `level_shift` | 15.5 |
| q0.20 | 0.69 | 82/2000 (4%) | 4129/36244 (11%) | 21.1% `level_shift` | 17.2 |
| q0.15 | 0.63 | 50/2000 (2%) | 5368/40361 (13%) | 24.0% `level_shift` | 19.0 |
| q0.10 | 0.54 | 11/2000 (1%) | 9614/48009 (20%) | 34.2% `level_shift` | 21.5 |
| q0.05 | 0.40 | 0/2000 (0%) | 25397/66777 (38%) | 52.0% `level_shift` | 29.0 |

Same origins (n = 108981): `baseline_linear_7d_gaps` 10.9 d, `baseline_delta_7d_gaps` 13.4 d, `theil_sen_gaps` 8.1 d.

Gate against `baseline_linear_7d`, `baseline_delta_7d`: **fail**.
- failed: false-crossing rate 0.405 (95% CI 0.200-0.583) > 0.1 on scenario level_shift (17 of 42 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.115 (95% CI 0.000-0.279) straddles the 0.1 cap on scenario steady_with_bursts: run more seeds

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.405 (95% CI 0.200-0.583) > 0.1 on scenario level_shift (17 of 42 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.115 (95% CI 0.000-0.279) straddles the 0.1 cap on scenario steady_with_bursts: run more seeds

## nights_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 193/2400 | 319/157339 | 12.1 | 7.5 | n/a | n/a | 1.00 | 0.000 | 47/53 | 2000/2000 | 0.5 |
| `baseline_delta_7d` | 185/2400 | 302/157339 | 14.7 | 8.3 | n/a | n/a | 1.00 | 0.000 | 55/61 | 2000/2000 | 0.5 |
| `baseline_linear_7d_gaps` | 2400/2400 | 135530/157339 | 11.9 | 6.7 | n/a | n/a | 0.02 | 0.009 | 6290/23581 | 672/2000 | 9.8 |
| `baseline_delta_7d_gaps` | 2400/2400 | 132584/157339 | 13.4 | 7.9 | n/a | n/a | 0.06 | 0.064 | 9756/25334 | 732/2000 | 9.5 |
| `theil_sen_14d` | 0/2400 | 0/157339 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 135184/157339 | 8.4 | 4.2 | 0.79 | 26.8 | 0.01 | 0.001 | 2782/27168 | 258/2000 | 13.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 374/2000 (19%) | 2217/23367 (9%) | 15.9% `level_shift` | 11.7 |
| q0.50 | 0.91 | 282/2000 (14%) | 2626/26209 (10%) | 16.7% `level_shift` | 12.8 |
| q0.45 (used) | 0.89 | 258/2000 (13%) | 2782/27168 (10%) | 17.1% `level_shift` | 13.0 |
| q0.40 | 0.85 | 227/2000 (11%) | 2936/28384 (10%) | 17.7% `level_shift` | 13.7 |
| q0.35 | 0.82 | 191/2000 (10%) | 3133/29795 (11%) | 18.1% `level_shift` | 14.0 |
| q0.30 | 0.78 | 160/2000 (8%) | 3412/31633 (11%) | 18.7% `level_shift` | 14.8 |
| q0.25 | 0.74 | 129/2000 (6%) | 3904/33936 (12%) | 20.0% `level_shift` | 15.8 |
| q0.20 | 0.69 | 96/2000 (5%) | 4717/37044 (13%) | 21.8% `level_shift` | 17.3 |
| q0.15 | 0.63 | 58/2000 (3%) | 6222/41167 (15%) | 25.5% `level_shift` | 19.2 |
| q0.10 | 0.54 | 19/2000 (1%) | 10787/48679 (22%) | 35.6% `level_shift` | 22.0 |
| q0.05 | 0.40 | 1/2000 (0%) | 26815/67457 (40%) | 52.8% `level_shift` | 29.5 |

Same origins (n = 111291): `baseline_linear_7d_gaps` 11.6 d, `baseline_delta_7d_gaps` 13.4 d, `theil_sen_gaps` 8.2 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.536 (95% CI 0.421-0.687) > 0.1 on scenario level_shift+nights_off (37 of 69 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.133 (95% CI 0.009-0.308) straddles the 0.1 cap on scenario steady_with_bursts+nights_off: run more seeds

## weekends_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/113104 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/113104 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 90963/113104 | 12.5 | 7.6 | n/a | n/a | 0.03 | 0.005 | 3896/15958 | 701/2000 | 9.3 |
| `baseline_delta_7d_gaps` | 2400/2400 | 88957/113104 | 13.4 | 7.8 | n/a | n/a | 0.07 | 0.056 | 5885/17334 | 715/2000 | 9.0 |
| `theil_sen_14d` | 0/2400 | 0/113104 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 89797/113104 | 7.7 | 3.8 | 0.78 | 25.2 | 0.03 | 0.000 | 1437/19233 | 268/2000 | 12.8 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 401/2000 (20%) | 1095/16476 (7%) | 18.3% `level_shift` | 10.7 |
| q0.50 | 0.91 | 304/2000 (15%) | 1362/18481 (7%) | 19.4% `level_shift` | 12.2 |
| q0.45 (used) | 0.89 | 268/2000 (13%) | 1437/19233 (7%) | 19.9% `level_shift` | 12.8 |
| q0.40 | 0.85 | 237/2000 (12%) | 1588/20116 (8%) | 20.4% `level_shift` | 13.3 |
| q0.35 | 0.82 | 201/2000 (10%) | 1722/21137 (8%) | 20.8% `level_shift` | 14.0 |
| q0.30 | 0.78 | 152/2000 (8%) | 1913/22369 (9%) | 21.7% `level_shift` | 14.5 |
| q0.25 | 0.74 | 106/2000 (5%) | 2185/23967 (9%) | 22.7% `level_shift` | 15.2 |
| q0.20 | 0.69 | 60/2000 (3%) | 2610/26143 (10%) | 23.9% `level_shift` | 16.7 |
| q0.15 | 0.63 | 28/2000 (1%) | 3431/29030 (12%) | 27.1% `level_shift` | 18.7 |
| q0.10 | 0.54 | 7/2000 (0%) | 6496/34256 (19%) | 35.7% `level_shift` | 21.7 |
| q0.05 | 0.40 | 0/2000 (0%) | 17739/47122 (38%) | 51.2% `level_shift` | 29.5 |

Same origins (n = 73171): `baseline_linear_7d_gaps` 12.2 d, `baseline_delta_7d_gaps` 13.5 d, `theil_sen_gaps` 7.4 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive, point over cap: false-crossing rate 0.130 (95% CI 0.030-0.232) straddles the 0.1 cap on scenario level_shift+weekends_off: run more seeds

## five_day_hole

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 2400/2400 | 120680/155363 | 11.2 | 6.4 | n/a | n/a | 0.13 | 0.008 | 5565/21027 | 834/2000 | 9.2 |
| `baseline_delta_7d` | 2400/2400 | 117936/155363 | 13.7 | 8.5 | n/a | n/a | 0.17 | 0.064 | 8998/22117 | 959/2000 | 8.3 |
| `baseline_linear_7d_gaps` | 2400/2400 | 133386/155363 | 12.2 | 6.8 | n/a | n/a | 0.04 | 0.013 | 6260/22818 | 720/2000 | 9.5 |
| `baseline_delta_7d_gaps` | 2400/2400 | 130141/155363 | 15.4 | 9.5 | n/a | n/a | 0.09 | 0.068 | 9205/22915 | 900/2000 | 8.3 |
| `theil_sen_14d` | 2400/2400 | 93414/155363 | 7.9 | 4.1 | 0.75 | 20.4 | 0.27 | 0.001 | 2584/18432 | 798/2000 | 10.2 |
| `theil_sen_gaps` | 2400/2400 | 133968/155363 | 10.3 | 5.8 | 0.73 | 28.9 | 0.01 | 0.005 | 2474/24167 | 432/2000 | 12.2 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 591/2000 (30%) | 2073/20680 (10%) | 15.7% `level_shift` | 10.3 |
| q0.50 | 0.91 | 482/2000 (24%) | 2395/23305 (10%) | 16.7% `level_shift` | 11.7 |
| q0.45 (used) | 0.89 | 432/2000 (22%) | 2474/24167 (10%) | 17.0% `level_shift` | 12.2 |
| q0.40 | 0.85 | 397/2000 (20%) | 2654/25244 (11%) | 17.5% `level_shift` | 12.7 |
| q0.35 | 0.82 | 344/2000 (17%) | 2868/26524 (11%) | 18.3% `level_shift` | 13.0 |
| q0.30 | 0.78 | 299/2000 (15%) | 3183/28118 (11%) | 19.0% `level_shift` | 13.7 |
| q0.25 | 0.74 | 233/2000 (12%) | 3767/30182 (12%) | 20.4% `level_shift` | 14.3 |
| q0.20 | 0.69 | 173/2000 (9%) | 4675/33100 (14%) | 22.5% `level_shift` | 15.3 |
| q0.15 | 0.63 | 114/2000 (6%) | 6066/36747 (17%) | 25.9% `level_shift` | 17.2 |
| q0.10 | 0.54 | 62/2000 (3%) | 9997/43665 (23%) | 34.7% `level_shift` | 20.2 |
| q0.05 | 0.40 | 16/2000 (1%) | 24322/62086 (39%) | 51.3% `level_shift` | 27.2 |

Same origins (n = 109026): `baseline_linear_7d_gaps` 11.9 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 10.1 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.703 (95% CI 0.597-0.801) > 0.1 on scenario level_shift+five_day_hole (137 of 195 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.183 (95% CI 0.084-0.307) straddles the 0.1 cap on scenario steady_with_bursts+five_day_hole: run more seeds
- inconclusive: inconclusive, point over cap: missed-alert rate 0.216 (95% CI 0.198-0.234) straddles the 20% ceiling: run more seeds

## laptop

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/113597 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 1999/1999 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/113597 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 1999/1999 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 89670/113597 | 13.9 | 8.5 | n/a | n/a | 0.06 | 0.023 | 5335/16803 | 753/1999 | 9.2 |
| `baseline_delta_7d_gaps` | 2400/2400 | 88278/113597 | 15.6 | 9.5 | n/a | n/a | 0.09 | 0.051 | 5939/16594 | 802/1999 | 8.5 |
| `theil_sen_14d` | 0/2400 | 0/113597 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 1999/1999 | n/a |
| `theil_sen_gaps` | 2400/2400 | 90009/113597 | 9.5 | 5.6 | 0.75 | 26.9 | 0.03 | 0.003 | 1510/18146 | 325/1999 | 11.9 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 483/1999 (24%) | 1128/15624 (7%) | 17.3% `level_shift` | 10.3 |
| q0.50 | 0.91 | 366/1999 (18%) | 1397/17504 (8%) | 18.7% `level_shift` | 11.4 |
| q0.45 (used) | 0.89 | 325/1999 (16%) | 1510/18146 (8%) | 19.2% `level_shift` | 11.9 |
| q0.40 | 0.85 | 281/1999 (14%) | 1609/18890 (9%) | 19.6% `level_shift` | 12.5 |
| q0.35 | 0.82 | 228/1999 (11%) | 1768/19833 (9%) | 20.5% `level_shift` | 13.3 |
| q0.30 | 0.78 | 181/1999 (9%) | 2050/20979 (10%) | 21.5% `level_shift` | 14.0 |
| q0.25 | 0.74 | 144/1999 (7%) | 2426/22480 (11%) | 22.6% `level_shift` | 14.5 |
| q0.20 | 0.69 | 116/1999 (6%) | 3096/24474 (13%) | 24.8% `level_shift` | 16.0 |
| q0.15 | 0.63 | 78/1999 (4%) | 4236/27080 (16%) | 27.7% `level_shift` | 17.9 |
| q0.10 | 0.54 | 38/1999 (2%) | 7134/32039 (22%) | 35.2% `level_shift` | 21.0 |
| q0.05 | 0.40 | 1/1999 (0%) | 17328/44740 (39%) | 50.0% `level_shift` | 29.0 |

Same origins (n = 71899): `baseline_linear_7d_gaps` 13.6 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 9.3 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.284 (95% CI 0.216-0.346) > 0.1 on scenario level_shift+laptop (58 of 204 no-crossing origins)
- inconclusive: inconclusive: false-crossing rate 0.100 (95% CI 0.000-0.208) straddles the 0.1 cap on scenario steady_with_bursts+laptop: run more seeds

## one_a_day

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/157720 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/157720 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 109623/157720 | 12.2 | 6.7 | n/a | n/a | 0.07 | 0.031 | 9504/26100 | 688/2000 | 10.0 |
| `baseline_delta_7d_gaps` | 2400/2400 | 109026/157720 | 12.2 | 6.6 | n/a | n/a | 0.08 | 0.039 | 10143/26474 | 657/2000 | 10.0 |
| `theil_sen_14d` | 0/2400 | 0/157720 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 110046/157720 | 7.0 | 3.2 | 0.80 | 21.5 | 0.04 | 0.000 | 2673/29521 | 167/2000 | 14.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 246/2000 (12%) | 2127/25711 (8%) | 17.4% `level_shift` | 13.0 |
| q0.50 | 0.91 | 184/2000 (9%) | 2488/28532 (9%) | 18.6% `level_shift` | 14.0 |
| q0.45 (used) | 0.89 | 167/2000 (8%) | 2673/29521 (9%) | 19.1% `level_shift` | 14.0 |
| q0.40 | 0.85 | 148/2000 (7%) | 2897/30706 (9%) | 19.4% `level_shift` | 15.0 |
| q0.35 | 0.82 | 128/2000 (6%) | 3175/32104 (10%) | 20.0% `level_shift` | 15.0 |
| q0.30 | 0.78 | 102/2000 (5%) | 3571/33848 (11%) | 20.8% `level_shift` | 16.0 |
| q0.25 | 0.74 | 84/2000 (4%) | 4099/35990 (11%) | 22.0% `level_shift` | 17.0 |
| q0.20 | 0.69 | 71/2000 (4%) | 5065/38878 (13%) | 24.0% `level_shift` | 19.0 |
| q0.15 | 0.63 | 54/2000 (3%) | 7035/42715 (16%) | 27.8% `level_shift` | 20.0 |
| q0.10 | 0.54 | 28/2000 (1%) | 11948/49548 (24%) | 35.7% `level_shift` | 23.0 |
| q0.05 | 0.40 | 8/2000 (0%) | 25691/65260 (39%) | 49.0% `level_shift` | 30.0 |

Same origins (n = 88312): `baseline_linear_7d_gaps` 12.0 d, `baseline_delta_7d_gaps` 12.0 d, `theil_sen_gaps` 6.7 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.
