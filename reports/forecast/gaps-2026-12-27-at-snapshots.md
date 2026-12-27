# Forecasts on a PC that is not always on

Code `dbc2b803623b14fd8300e5aebf1d57a564b6354c`, base seed 5213894658490500475, 400 held-out seeds x 6 disks per setting. With gaps, a forecast is asked for at a snapshot, about once a day. Lowest alert quantile within 22.5% false alerts here: q0.50. MAE is over each forecaster's own answers; the common-support line compares them on the same origins. Baselines have no interval, so coverage is n/a.

## always_on

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 2400/2400 | 133854/157827 | 11.2 | 6.3 | n/a | n/a | 0.01 | 0.003 | 5470/22841 | 688/2000 | 9.7 |
| `baseline_delta_7d` | 2400/2400 | 130688/157827 | 13.5 | 8.0 | n/a | n/a | 0.06 | 0.061 | 9468/24285 | 786/2000 | 8.7 |
| `baseline_linear_7d_gaps` | 2400/2400 | 133854/157827 | 11.2 | 6.3 | n/a | n/a | 0.01 | 0.003 | 5470/22841 | 688/2000 | 9.7 |
| `baseline_delta_7d_gaps` | 2400/2400 | 130688/157827 | 13.5 | 8.0 | n/a | n/a | 0.06 | 0.061 | 9468/24285 | 786/2000 | 8.7 |
| `theil_sen_14d` | 2400/2400 | 118609/157827 | 7.8 | 4.0 | 0.78 | 19.9 | 0.02 | 0.000 | 2156/22768 | 411/2000 | 11.2 |
| `theil_sen_gaps` | 2400/2400 | 133120/157827 | 8.3 | 4.4 | 0.78 | 26.4 | 0.01 | 0.000 | 2668/25606 | 336/2000 | 12.3 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 414/2000 (21%) | 2151/22664 (9%) | 18.5% `level_shift` | 11.2 |
| q0.50 (used) | 0.91 | 336/2000 (17%) | 2668/25606 (10%) | 19.9% `level_shift` | 12.3 |
| q0.45 | 0.89 | 318/2000 (16%) | 2839/26634 (11%) | 20.2% `level_shift` | 12.7 |
| q0.40 | 0.85 | 282/2000 (14%) | 2995/27901 (11%) | 20.7% `level_shift` | 13.2 |
| q0.35 | 0.82 | 232/2000 (12%) | 3235/29379 (11%) | 21.2% `level_shift` | 13.7 |
| q0.30 | 0.78 | 183/2000 (9%) | 3595/31190 (12%) | 21.9% `level_shift` | 14.3 |
| q0.25 | 0.74 | 144/2000 (7%) | 4070/33582 (12%) | 23.0% `level_shift` | 15.3 |
| q0.20 | 0.69 | 80/2000 (4%) | 4634/36709 (13%) | 24.4% `level_shift` | 17.0 |
| q0.15 | 0.63 | 48/2000 (2%) | 5790/40776 (14%) | 27.0% `level_shift` | 18.8 |
| q0.10 | 0.54 | 15/2000 (1%) | 9894/48290 (20%) | 36.5% `level_shift` | 21.5 |
| q0.05 | 0.40 | 1/2000 (0%) | 26214/67602 (39%) | 53.2% `level_shift` | 28.8 |

Same origins (n = 109954): `baseline_linear_7d_gaps` 11.0 d, `baseline_delta_7d_gaps` 13.6 d, `theil_sen_gaps` 8.2 d.

Gate against `baseline_linear_7d`, `baseline_delta_7d`: **inconclusive**.
- inconclusive: inconclusive, point over cap: false-crossing rate 0.226 (95% CI 0.000-0.464) straddles the 0.1 cap on scenario steady_with_bursts: run more seeds

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive, point over cap: false-crossing rate 0.226 (95% CI 0.000-0.464) straddles the 0.1 cap on scenario steady_with_bursts: run more seeds

## nights_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 173/2400 | 267/158296 | 11.4 | 6.3 | n/a | n/a | 1.00 | 0.000 | 40/47 | 2000/2000 | 0.7 |
| `baseline_delta_7d` | 169/2400 | 260/158296 | 13.1 | 8.4 | n/a | n/a | 1.00 | 0.000 | 41/47 | 2000/2000 | 0.8 |
| `baseline_linear_7d_gaps` | 2400/2400 | 136472/158296 | 12.0 | 6.8 | n/a | n/a | 0.02 | 0.008 | 6586/23702 | 661/2000 | 9.8 |
| `baseline_delta_7d_gaps` | 2400/2400 | 133524/158296 | 13.5 | 8.1 | n/a | n/a | 0.06 | 0.062 | 9921/25380 | 718/2000 | 9.2 |
| `theil_sen_14d` | 0/2400 | 0/158296 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 136124/158296 | 8.5 | 4.3 | 0.78 | 26.7 | 0.01 | 0.001 | 2947/26446 | 282/2000 | 12.7 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 381/2000 (19%) | 2548/23458 (11%) | 18.4% `level_shift` | 11.3 |
| q0.50 (used) | 0.91 | 282/2000 (14%) | 2947/26446 (11%) | 19.7% `level_shift` | 12.7 |
| q0.45 | 0.89 | 256/2000 (13%) | 3100/27512 (11%) | 20.0% `level_shift` | 13.0 |
| q0.40 | 0.85 | 220/2000 (11%) | 3313/28771 (12%) | 20.6% `level_shift` | 13.7 |
| q0.35 | 0.82 | 198/2000 (10%) | 3597/30154 (12%) | 21.2% `level_shift` | 14.0 |
| q0.30 | 0.78 | 163/2000 (8%) | 3928/31980 (12%) | 22.0% `level_shift` | 14.8 |
| q0.25 | 0.74 | 129/2000 (6%) | 4336/34280 (13%) | 22.9% `level_shift` | 15.9 |
| q0.20 | 0.69 | 97/2000 (5%) | 5093/37384 (14%) | 24.6% `level_shift` | 17.6 |
| q0.15 | 0.63 | 59/2000 (3%) | 6549/41493 (16%) | 28.3% `level_shift` | 19.2 |
| q0.10 | 0.54 | 21/2000 (1%) | 10979/48865 (22%) | 37.8% `level_shift` | 22.0 |
| q0.05 | 0.40 | 4/2000 (0%) | 27614/68195 (40%) | 54.3% `level_shift` | 29.3 |

Same origins (n = 112339): `baseline_linear_7d_gaps` 11.8 d, `baseline_delta_7d_gaps` 13.5 d, `theil_sen_gaps` 8.3 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.675 (95% CI 0.371-0.905) > 0.1 on scenario level_shift+nights_off (27 of 40 no-crossing origins)
- inconclusive: inconclusive, point over cap: false-crossing rate 0.256 (95% CI 0.056-0.457) straddles the 0.1 cap on scenario steady_with_bursts+nights_off: run more seeds

## weekends_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/113808 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/113808 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 91485/113808 | 12.6 | 7.8 | n/a | n/a | 0.02 | 0.004 | 4068/16051 | 695/2000 | 9.2 |
| `baseline_delta_7d_gaps` | 2400/2400 | 89347/113808 | 13.5 | 7.9 | n/a | n/a | 0.07 | 0.051 | 5856/17367 | 726/2000 | 9.2 |
| `theil_sen_14d` | 0/2400 | 0/113808 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 90220/113808 | 7.8 | 3.9 | 0.78 | 25.2 | 0.03 | 0.000 | 1609/18815 | 282/2000 | 12.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 361/2000 (18%) | 1322/16698 (8%) | 21.0% `level_shift` | 10.7 |
| q0.50 (used) | 0.91 | 282/2000 (14%) | 1609/18815 (9%) | 22.4% `level_shift` | 12.0 |
| q0.45 | 0.89 | 265/2000 (13%) | 1709/19522 (9%) | 22.7% `level_shift` | 12.8 |
| q0.40 | 0.85 | 232/2000 (12%) | 1865/20409 (9%) | 23.1% `level_shift` | 13.3 |
| q0.35 | 0.82 | 195/2000 (10%) | 2034/21422 (9%) | 24.0% `level_shift` | 14.0 |
| q0.30 | 0.78 | 147/2000 (7%) | 2207/22729 (10%) | 24.6% `level_shift` | 14.5 |
| q0.25 | 0.74 | 114/2000 (6%) | 2513/24365 (10%) | 25.5% `level_shift` | 15.2 |
| q0.20 | 0.69 | 66/2000 (3%) | 2898/26506 (11%) | 27.0% `level_shift` | 16.8 |
| q0.15 | 0.63 | 31/2000 (2%) | 3772/29349 (13%) | 29.9% `level_shift` | 18.5 |
| q0.10 | 0.54 | 6/2000 (0%) | 6816/34561 (20%) | 37.9% `level_shift` | 21.5 |
| q0.05 | 0.40 | 0/2000 (0%) | 18393/47783 (38%) | 52.8% `level_shift` | 29.5 |

Same origins (n = 73867): `baseline_linear_7d_gaps` 12.4 d, `baseline_delta_7d_gaps` 13.6 d, `theil_sen_gaps` 7.5 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.

## five_day_hole

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 2400/2400 | 121605/156104 | 11.4 | 6.6 | n/a | n/a | 0.13 | 0.007 | 5580/20753 | 862/2000 | 9.0 |
| `baseline_delta_7d` | 2400/2400 | 118663/156104 | 13.8 | 8.7 | n/a | n/a | 0.18 | 0.059 | 8997/21915 | 987/2000 | 8.2 |
| `baseline_linear_7d_gaps` | 2400/2400 | 134343/156104 | 12.4 | 6.9 | n/a | n/a | 0.04 | 0.012 | 6282/22798 | 735/2000 | 9.3 |
| `baseline_delta_7d_gaps` | 2400/2400 | 130926/156104 | 15.4 | 9.6 | n/a | n/a | 0.09 | 0.063 | 9295/22826 | 934/2000 | 8.2 |
| `theil_sen_14d` | 2400/2400 | 94397/156104 | 8.0 | 4.1 | 0.75 | 20.4 | 0.27 | 0.000 | 2689/18120 | 850/2000 | 10.3 |
| `theil_sen_gaps` | 2400/2400 | 134489/156104 | 10.4 | 5.9 | 0.73 | 28.7 | 0.01 | 0.004 | 2615/23349 | 504/2000 | 11.8 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 623/2000 (31%) | 2164/20722 (10%) | 18.0% `level_shift` | 10.5 |
| q0.50 (used) | 0.91 | 504/2000 (25%) | 2615/23349 (11%) | 19.5% `level_shift` | 11.8 |
| q0.45 | 0.89 | 471/2000 (24%) | 2815/24293 (12%) | 20.1% `level_shift` | 12.2 |
| q0.40 | 0.85 | 428/2000 (21%) | 2972/25389 (12%) | 20.6% `level_shift` | 12.7 |
| q0.35 | 0.82 | 363/2000 (18%) | 3274/26802 (12%) | 21.5% `level_shift` | 13.2 |
| q0.30 | 0.78 | 305/2000 (15%) | 3633/28402 (13%) | 22.5% `level_shift` | 13.8 |
| q0.25 | 0.74 | 250/2000 (12%) | 4193/30539 (14%) | 24.0% `level_shift` | 14.5 |
| q0.20 | 0.69 | 191/2000 (10%) | 5166/33501 (15%) | 26.2% `level_shift` | 15.5 |
| q0.15 | 0.63 | 130/2000 (6%) | 6691/37245 (18%) | 29.4% `level_shift` | 17.7 |
| q0.10 | 0.54 | 72/2000 (4%) | 11035/44420 (25%) | 38.0% `level_shift` | 20.2 |
| q0.05 | 0.40 | 10/2000 (0%) | 25246/63075 (40%) | 52.7% `level_shift` | 27.5 |

Same origins (n = 109875): `baseline_linear_7d_gaps` 12.0 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 10.2 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.765 (95% CI 0.629-0.886) > 0.1 on scenario level_shift+five_day_hole (104 of 136 no-crossing origins)
- failed: missed-alert rate 0.252 (95% CI 0.234-0.272) > the 20% ceiling (504 of 2000 crossings missed), whatever the baselines miss
- inconclusive: inconclusive, point over cap: false-crossing rate 0.234 (95% CI 0.095-0.403) straddles the 0.1 cap on scenario steady_with_bursts+five_day_hole: run more seeds

## laptop

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/114388 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/114388 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 90224/114388 | 13.9 | 8.4 | n/a | n/a | 0.06 | 0.021 | 5280/17034 | 717/2000 | 9.4 |
| `baseline_delta_7d_gaps` | 2400/2400 | 89177/114388 | 15.6 | 9.6 | n/a | n/a | 0.09 | 0.049 | 5915/16952 | 749/2000 | 9.0 |
| `theil_sen_14d` | 0/2400 | 0/114388 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 90546/114388 | 9.6 | 5.7 | 0.75 | 27.2 | 0.03 | 0.002 | 1599/17467 | 374/2000 | 11.3 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 466/2000 (23%) | 1295/15602 (8%) | 20.3% `level_shift` | 10.3 |
| q0.50 (used) | 0.91 | 374/2000 (19%) | 1599/17467 (9%) | 22.2% `level_shift` | 11.3 |
| q0.45 | 0.89 | 347/2000 (17%) | 1702/18047 (9%) | 22.6% `level_shift` | 11.7 |
| q0.40 | 0.85 | 304/2000 (15%) | 1854/18902 (10%) | 23.2% `level_shift` | 12.3 |
| q0.35 | 0.82 | 266/2000 (13%) | 2065/19833 (10%) | 24.0% `level_shift` | 13.0 |
| q0.30 | 0.78 | 230/2000 (12%) | 2371/21115 (11%) | 25.2% `level_shift` | 13.8 |
| q0.25 | 0.74 | 184/2000 (9%) | 2759/22575 (12%) | 26.1% `level_shift` | 14.3 |
| q0.20 | 0.69 | 136/2000 (7%) | 3412/24575 (14%) | 28.0% `level_shift` | 15.5 |
| q0.15 | 0.63 | 96/2000 (5%) | 4489/27084 (17%) | 31.4% `level_shift` | 17.2 |
| q0.10 | 0.54 | 44/2000 (2%) | 7318/31992 (23%) | 38.3% `level_shift` | 20.3 |
| q0.05 | 0.40 | 7/2000 (0%) | 17839/45193 (39%) | 52.3% `level_shift` | 28.2 |

Same origins (n = 72639): `baseline_linear_7d_gaps` 13.6 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 9.4 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.261 (95% CI 0.172-0.344) > 0.1 on scenario level_shift+laptop (47 of 180 no-crossing origins)
- inconclusive: inconclusive: false-crossing rate 0.067 (95% CI 0.014-0.127) straddles the 0.1 cap on scenario steady_with_bursts+laptop: run more seeds
- inconclusive: inconclusive: missed-alert rate 0.187 (95% CI 0.172-0.204) straddles the 20% ceiling: run more seeds

## one_a_day

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/2400 | 0/158777 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_delta_7d` | 0/2400 | 0/158777 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `baseline_linear_7d_gaps` | 2400/2400 | 110854/158777 | 12.2 | 6.6 | n/a | n/a | 0.07 | 0.030 | 9585/26280 | 680/2000 | 10.0 |
| `baseline_delta_7d_gaps` | 2400/2400 | 109962/158777 | 12.3 | 6.7 | n/a | n/a | 0.08 | 0.038 | 9805/26671 | 608/2000 | 10.0 |
| `theil_sen_14d` | 0/2400 | 0/158777 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 2000/2000 | n/a |
| `theil_sen_gaps` | 2400/2400 | 111116/158777 | 7.1 | 3.2 | 0.80 | 21.4 | 0.04 | 0.000 | 3098/29034 | 186/2000 | 14.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 250/2000 (12%) | 2538/26064 (10%) | 21.0% `level_shift` | 13.0 |
| q0.50 (used) | 0.91 | 186/2000 (9%) | 3098/29034 (11%) | 22.2% `level_shift` | 14.0 |
| q0.45 | 0.89 | 171/2000 (9%) | 3279/30043 (11%) | 22.3% `level_shift` | 14.0 |
| q0.40 | 0.85 | 154/2000 (8%) | 3476/31224 (11%) | 22.7% `level_shift` | 15.0 |
| q0.35 | 0.82 | 137/2000 (7%) | 3727/32605 (11%) | 23.4% `level_shift` | 15.0 |
| q0.30 | 0.78 | 115/2000 (6%) | 4135/34407 (12%) | 24.2% `level_shift` | 16.0 |
| q0.25 | 0.74 | 93/2000 (5%) | 4748/36707 (13%) | 25.5% `level_shift` | 17.0 |
| q0.20 | 0.69 | 72/2000 (4%) | 5781/39632 (15%) | 27.7% `level_shift` | 19.0 |
| q0.15 | 0.63 | 42/2000 (2%) | 7699/43420 (18%) | 31.4% `level_shift` | 20.0 |
| q0.10 | 0.54 | 21/2000 (1%) | 12661/50351 (25%) | 39.3% `level_shift` | 23.0 |
| q0.05 | 0.40 | 4/2000 (0%) | 26685/66277 (40%) | 51.5% `level_shift` | 30.0 |

Same origins (n = 89417): `baseline_linear_7d_gaps` 12.1 d, `baseline_delta_7d_gaps` 12.2 d, `theil_sen_gaps` 6.8 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.

## Real snapshots

- C:\ {'snapshots': 21, 'span_days': 54.07, 'observed_days': 3.59, 'snapshots_in_window': 20, 'used_pct': 77.0, 'now': {'reason': '3.6 observed days, needs 7'}, 'origins': 48, 'answered': 0}
- D:\ {'snapshots': 21, 'span_days': 54.07, 'observed_days': 3.59, 'snapshots_in_window': 20, 'used_pct': 29.2, 'now': {'reason': '3.6 observed days, needs 7'}, 'origins': 48, 'answered': 0}
