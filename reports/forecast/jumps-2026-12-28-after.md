# Forecasts on a PC that is not always on

Code `310706c523016c0942f96a9b99c451d353ec3f6b`, base seed 4674771530008508333, 400 held-out seeds x 6 disks per setting. With gaps, a forecast is asked for at a snapshot, about once a day. Lowest alert quantile within 22.5% false alerts here: q0.25. MAE is over each forecaster's own answers; the common-support line compares them on the same origins. Baselines have no interval, so coverage is n/a.

## always_on

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 2400/2400 | 133038/156934 | 11.1 | 6.2 | n/a | n/a | 0.01 | 0.003 | 5343/22816 | 657/2000 | 9.7 |
| `baseline_delta_7d` | 2400/2400 | 129751/156934 | 13.4 | 7.8 | n/a | n/a | 0.06 | 0.061 | 9311/24258 | 783/2000 | 9.0 |
| `baseline_linear_7d_gaps` | 2400/2400 | 133054/156934 | 11.1 | 6.2 | n/a | n/a | 0.01 | 0.003 | 5341/22826 | 657/2000 | 9.7 |
| `baseline_delta_7d_gaps` | 2400/2400 | 129767/156934 | 13.4 | 7.8 | n/a | n/a | 0.06 | 0.061 | 9309/24266 | 783/2000 | 9.0 |
| `theil_sen_14d` | 2400/2400 | 117989/156934 | 7.7 | 3.8 | 0.78 | 19.8 | 0.02 | 0.000 | 2033/22657 | 429/2000 | 11.2 |
| `theil_sen_gaps` | 2400/2400 | 135140/156934 | 7.9 | 4.0 | 0.78 | 25.4 | 0.00 | 0.001 | 2162/25914 | 328/2000 | 12.7 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 438/2000 (22%) | 1762/22323 (8%) | 12.2% `level_shift` | 11.2 |
| q0.50 | 0.92 | 360/2000 (18%) | 2012/24917 (8%) | 13.2% `level_shift` | 12.3 |
| q0.45 (used) | 0.89 | 328/2000 (16%) | 2162/25914 (8%) | 13.6% `level_shift` | 12.7 |
| q0.40 | 0.86 | 287/2000 (14%) | 2287/27178 (8%) | 14.1% `level_shift` | 13.2 |
| q0.35 | 0.83 | 251/2000 (13%) | 2508/28450 (9%) | 14.5% `level_shift` | 13.7 |
| q0.30 | 0.79 | 182/2000 (9%) | 2736/30271 (9%) | 15.4% `level_shift` | 14.3 |
| q0.25 | 0.74 | 133/2000 (7%) | 3102/32578 (10%) | 16.5% `level_shift` | 15.3 |
| q0.20 | 0.69 | 87/2000 (4%) | 3721/35549 (10%) | 18.0% `level_shift` | 17.0 |
| q0.15 | 0.63 | 54/2000 (3%) | 4875/39714 (12%) | 21.0% `level_shift` | 18.8 |
| q0.10 | 0.55 | 13/2000 (1%) | 8925/47179 (19%) | 31.7% `level_shift` | 21.5 |
| q0.05 | 0.41 | 1/2000 (0%) | 24801/66116 (38%) | 52.4% `level_shift` | 29.5 |

Same origins (n = 110338): `baseline_linear_7d_gaps` 10.8 d, `baseline_delta_7d_gaps` 13.3 d, `theil_sen_gaps` 7.9 d.

Gate against `baseline_linear_7d`, `baseline_delta_7d`: **fail**.
- failed: false-crossing rate 0.524 (95% CI 0.348-0.673) > 0.1 on scenario level_shift (22 of 42 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.115 (95% CI 0.000-0.279) straddles the 0.1 cap on scenario steady_with_bursts: run more seeds

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.524 (95% CI 0.348-0.673) > 0.1 on scenario level_shift (22 of 42 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.115 (95% CI 0.000-0.279) straddles the 0.1 cap on scenario steady_with_bursts: run more seeds

## nights_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 193/2400 | 319/157339 | 12.1 | 7.5 | n/a | n/a | 1.00 | 0.000 | 47/53 | 2000/2000 | 0.5 |
| `baseline_delta_7d` | 185/2400 | 302/157339 | 14.7 | 8.3 | n/a | n/a | 1.00 | 0.000 | 55/61 | 2000/2000 | 0.5 |
| `baseline_linear_7d_gaps` | 2400/2400 | 135530/157339 | 11.9 | 6.7 | n/a | n/a | 0.02 | 0.009 | 6290/23581 | 672/2000 | 9.8 |
| `baseline_delta_7d_gaps` | 2400/2400 | 132584/157339 | 13.4 | 7.9 | n/a | n/a | 0.06 | 0.064 | 9756/25334 | 732/2000 | 9.5 |
| `theil_sen_14d` | 0/2400 | 0/157339 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 137947/157339 | 8.1 | 4.1 | 0.79 | 25.7 | 0.00 | 0.002 | 2523/26753 | 262/2000 | 13.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 374/2000 (19%) | 2026/23175 (9%) | 13.8% `noisy_high_variance` | 11.7 |
| q0.50 | 0.92 | 290/2000 (14%) | 2406/25780 (9%) | 14.4% `noisy_high_variance` | 12.7 |
| q0.45 (used) | 0.89 | 262/2000 (13%) | 2523/26753 (9%) | 14.5% `level_shift` | 13.0 |
| q0.40 | 0.86 | 230/2000 (12%) | 2686/27937 (10%) | 15.0% `level_shift` | 13.6 |
| q0.35 | 0.83 | 196/2000 (10%) | 2855/29291 (10%) | 15.5% `level_shift` | 14.0 |
| q0.30 | 0.79 | 164/2000 (8%) | 3126/31128 (10%) | 16.1% `level_shift` | 14.8 |
| q0.25 | 0.74 | 133/2000 (7%) | 3577/33423 (11%) | 17.4% `level_shift` | 15.7 |
| q0.20 | 0.69 | 101/2000 (5%) | 4330/36409 (12%) | 19.1% `level_shift` | 17.2 |
| q0.15 | 0.63 | 62/2000 (3%) | 5788/40539 (14%) | 23.0% `level_shift` | 19.0 |
| q0.10 | 0.55 | 22/2000 (1%) | 10113/47901 (21%) | 33.5% `level_shift` | 22.0 |
| q0.05 | 0.41 | 1/2000 (0%) | 26145/66732 (39%) | 53.1% `level_shift` | 29.7 |

Same origins (n = 112642): `baseline_linear_7d_gaps` 11.5 d, `baseline_delta_7d_gaps` 13.3 d, `theil_sen_gaps` 8.0 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.696 (95% CI 0.548-0.825) > 0.1 on scenario level_shift+nights_off (48 of 69 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.152 (95% CI 0.019-0.329) straddles the 0.1 cap on scenario steady_with_bursts+nights_off: run more seeds

## weekends_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/113104 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/113104 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 90963/113104 | 12.5 | 7.6 | n/a | n/a | 0.03 | 0.005 | 3896/15958 | 701/2000 | 9.3 |
| `baseline_delta_7d_gaps` | 2400/2400 | 88957/113104 | 13.4 | 7.8 | n/a | n/a | 0.07 | 0.056 | 5885/17334 | 715/2000 | 9.0 |
| `theil_sen_14d` | 0/2400 | 0/113104 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 91889/113104 | 7.4 | 3.7 | 0.79 | 24.2 | 0.01 | 0.000 | 1277/18948 | 279/2000 | 12.7 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 401/2000 (20%) | 959/16368 (6%) | 15.6% `level_shift` | 10.8 |
| q0.50 | 0.92 | 311/2000 (16%) | 1181/18199 (6%) | 16.5% `level_shift` | 12.0 |
| q0.45 (used) | 0.89 | 279/2000 (14%) | 1277/18948 (7%) | 16.9% `level_shift` | 12.7 |
| q0.40 | 0.86 | 248/2000 (12%) | 1383/19800 (7%) | 17.2% `level_shift` | 13.3 |
| q0.35 | 0.83 | 209/2000 (10%) | 1510/20813 (7%) | 17.5% `level_shift` | 13.8 |
| q0.30 | 0.79 | 157/2000 (8%) | 1686/22041 (8%) | 18.3% `level_shift` | 14.3 |
| q0.25 | 0.74 | 114/2000 (6%) | 1943/23658 (8%) | 19.4% `level_shift` | 15.2 |
| q0.20 | 0.69 | 64/2000 (3%) | 2316/25755 (9%) | 20.4% `level_shift` | 16.7 |
| q0.15 | 0.63 | 28/2000 (1%) | 3092/28692 (11%) | 23.8% `level_shift` | 18.5 |
| q0.10 | 0.55 | 9/2000 (0%) | 6036/33841 (18%) | 32.9% `level_shift` | 21.7 |
| q0.05 | 0.41 | 0/2000 (0%) | 17388/46877 (37%) | 51.4% `level_shift` | 29.8 |

Same origins (n = 74769): `baseline_linear_7d_gaps` 12.1 d, `baseline_delta_7d_gaps` 13.4 d, `theil_sen_gaps` 7.3 d.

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
| `theil_sen_gaps` | 2400/2400 | 136716/155363 | 10.0 | 5.6 | 0.74 | 27.7 | 0.00 | 0.005 | 2255/23780 | 440/2000 | 12.2 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 589/2000 (29%) | 1895/20518 (9%) | 12.8% `level_shift` | 10.3 |
| q0.50 | 0.92 | 483/2000 (24%) | 2137/22920 (9%) | 13.6% `level_shift` | 11.7 |
| q0.45 (used) | 0.89 | 440/2000 (22%) | 2255/23780 (9%) | 14.1% `level_shift` | 12.2 |
| q0.40 | 0.86 | 402/2000 (20%) | 2415/24836 (10%) | 14.6% `level_shift` | 12.5 |
| q0.35 | 0.83 | 353/2000 (18%) | 2591/26064 (10%) | 15.3% `level_shift` | 13.0 |
| q0.30 | 0.79 | 305/2000 (15%) | 2899/27651 (10%) | 16.3% `level_shift` | 13.5 |
| q0.25 | 0.74 | 239/2000 (12%) | 3427/29704 (12%) | 17.5% `level_shift` | 14.2 |
| q0.20 | 0.69 | 178/2000 (9%) | 4313/32525 (13%) | 19.6% `level_shift` | 15.2 |
| q0.15 | 0.63 | 118/2000 (6%) | 5640/36238 (16%) | 23.2% `level_shift` | 17.2 |
| q0.10 | 0.55 | 68/2000 (3%) | 9436/42972 (22%) | 32.5% `level_shift` | 20.2 |
| q0.05 | 0.41 | 18/2000 (1%) | 23706/61327 (39%) | 51.3% `level_shift` | 27.3 |

Same origins (n = 110461): `baseline_linear_7d_gaps` 11.8 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 10.0 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.779 (95% CI 0.683-0.866) > 0.1 on scenario level_shift+five_day_hole (152 of 195 no-crossing origins)
- failed: missed-alert rate 0.220 (95% CI 0.202-0.239) > the 20% ceiling (440 of 2000 crossings missed), whatever the baselines miss
- inconclusive: inconclusive, point over cap: false-crossing rate 0.183 (95% CI 0.084-0.307) straddles the 0.1 cap on scenario steady_with_bursts+five_day_hole: run more seeds

## laptop

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/113597 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 1999/1999 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/113597 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 1999/1999 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 89670/113597 | 13.9 | 8.5 | n/a | n/a | 0.06 | 0.023 | 5335/16803 | 753/1999 | 9.2 |
| `baseline_delta_7d_gaps` | 2400/2400 | 88278/113597 | 15.6 | 9.5 | n/a | n/a | 0.09 | 0.051 | 5939/16594 | 802/1999 | 8.5 |
| `theil_sen_14d` | 0/2400 | 0/113597 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 1999/1999 | n/a |
| `theil_sen_gaps` | 2400/2400 | 92359/113597 | 9.1 | 5.4 | 0.76 | 25.7 | 0.01 | 0.004 | 1464/18232 | 317/1999 | 12.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 463/1999 (23%) | 1120/15823 (7%) | 14.7% `level_shift` | 10.3 |
| q0.50 | 0.92 | 360/1999 (18%) | 1387/17591 (8%) | 15.9% `level_shift` | 11.4 |
| q0.45 (used) | 0.89 | 317/1999 (16%) | 1464/18232 (8%) | 16.2% `level_shift` | 12.0 |
| q0.40 | 0.86 | 279/1999 (14%) | 1589/18957 (8%) | 16.8% `level_shift` | 12.6 |
| q0.35 | 0.83 | 223/1999 (11%) | 1719/19872 (9%) | 17.6% `level_shift` | 13.3 |
| q0.30 | 0.79 | 179/1999 (9%) | 2018/21055 (10%) | 18.7% `level_shift` | 14.1 |
| q0.25 | 0.74 | 144/1999 (7%) | 2407/22579 (11%) | 19.9% `level_shift` | 14.9 |
| q0.20 | 0.69 | 114/1999 (6%) | 3054/24527 (12%) | 22.1% `level_shift` | 16.3 |
| q0.15 | 0.63 | 76/1999 (4%) | 4218/27194 (16%) | 25.4% `level_shift` | 18.0 |
| q0.10 | 0.55 | 38/1999 (2%) | 7076/32091 (22%) | 33.3% `level_shift` | 21.2 |
| q0.05 | 0.41 | 2/1999 (0%) | 17306/44782 (39%) | 50.3% `level_shift` | 29.5 |

Same origins (n = 73796): `baseline_linear_7d_gaps` 13.5 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 9.1 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.314 (95% CI 0.243-0.376) > 0.1 on scenario level_shift+laptop (64 of 204 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.111 (95% CI 0.009-0.212) straddles the 0.1 cap on scenario steady_with_bursts+laptop: run more seeds

## one_a_day

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/157720 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/157720 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 109623/157720 | 12.2 | 6.7 | n/a | n/a | 0.07 | 0.031 | 9504/26100 | 688/2000 | 10.0 |
| `baseline_delta_7d_gaps` | 2400/2400 | 109026/157720 | 12.2 | 6.6 | n/a | n/a | 0.08 | 0.039 | 10143/26474 | 657/2000 | 10.0 |
| `theil_sen_14d` | 0/2400 | 0/157720 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 110046/157720 | 7.0 | 3.2 | 0.79 | 20.2 | 0.04 | 0.000 | 2623/29274 | 171/2000 | 14.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 246/2000 (12%) | 2127/25711 (8%) | 17.4% `level_shift` | 13.0 |
| q0.50 | 0.92 | 189/2000 (9%) | 2455/28321 (9%) | 18.4% `level_shift` | 14.0 |
| q0.45 (used) | 0.89 | 171/2000 (9%) | 2623/29274 (9%) | 19.0% `level_shift` | 14.0 |
| q0.40 | 0.86 | 153/2000 (8%) | 2864/30468 (9%) | 19.4% `level_shift` | 15.0 |
| q0.35 | 0.83 | 132/2000 (7%) | 3115/31823 (10%) | 20.0% `level_shift` | 15.0 |
| q0.30 | 0.79 | 108/2000 (5%) | 3546/33585 (11%) | 20.6% `level_shift` | 16.0 |
| q0.25 | 0.74 | 85/2000 (4%) | 4041/35788 (11%) | 21.9% `level_shift` | 17.0 |
| q0.20 | 0.69 | 72/2000 (4%) | 4919/38544 (13%) | 23.6% `level_shift` | 18.0 |
| q0.15 | 0.63 | 57/2000 (3%) | 6844/42402 (16%) | 27.5% `level_shift` | 20.0 |
| q0.10 | 0.55 | 29/2000 (1%) | 11482/48976 (23%) | 35.1% `level_shift` | 23.0 |
| q0.05 | 0.41 | 8/2000 (0%) | 24915/64459 (39%) | 48.5% `level_shift` | 30.0 |

Same origins (n = 88312): `baseline_linear_7d_gaps` 12.0 d, `baseline_delta_7d_gaps` 12.0 d, `theil_sen_gaps` 6.7 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.
