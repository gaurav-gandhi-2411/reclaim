# Forecasts on a PC that is not always on

Code `e410c500a31c568585ca78a2d53b9beb8832f047`, base seed 1, 100 development seeds x 6 disks per setting. Origins at which the PC is off are left out. MAE is over each forecaster's own answers; the common-support line compares them on the same origins. Baselines have no interval, so coverage is n/a.

## always_on

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 600/600 | 33476/39542 | 11.2 | 6.3 | n/a | n/a | 0.01 | 0.003 | 1442/5654 | 177/500 | 9.5 |
| `baseline_delta_7d` | 600/600 | 32635/39542 | 13.5 | 7.9 | n/a | n/a | 0.06 | 0.063 | 2420/6087 | 207/500 | 8.5 |
| `baseline_linear_7d_gaps` | 600/600 | 33476/39542 | 11.2 | 6.3 | n/a | n/a | 0.01 | 0.003 | 1442/5654 | 177/500 | 9.5 |
| `baseline_delta_7d_gaps` | 600/600 | 32635/39542 | 13.5 | 7.9 | n/a | n/a | 0.06 | 0.063 | 2420/6087 | 207/500 | 8.5 |
| `theil_sen_14d` | 600/600 | 29708/39542 | 7.8 | 3.9 | 0.77 | 19.8 | 0.02 | 0.000 | 531/5720 | 102/500 | 11.3 |
| `theil_sen_gaps` | 600/600 | 33224/39542 | 8.4 | 4.4 | 0.78 | 25.6 | 0.01 | 0.000 | 837/7496 | 54/500 | 14.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 99/500 (20%) | 500/5686 (9%) | 18% `level_shift` | 11.2 |
| q0.50 | 0.90 | 79/500 (16%) | 607/6487 (9%) | 19% `level_shift` | 12.5 |
| q0.45 | 0.87 | 72/500 (14%) | 677/6760 (10%) | 20% `level_shift` | 13.0 |
| q0.40 | 0.84 | 65/500 (13%) | 746/7079 (11%) | 20% `level_shift` | 13.3 |
| q0.35 (used) | 0.81 | 54/500 (11%) | 837/7496 (11%) | 21% `level_shift` | 14.0 |
| q0.30 | 0.77 | 41/500 (8%) | 917/7953 (12%) | 21% `level_shift` | 14.7 |
| q0.25 | 0.72 | 34/500 (7%) | 1005/8587 (12%) | 22% `level_shift` | 15.7 |
| q0.20 | 0.67 | 24/500 (5%) | 1125/9433 (12%) | 23% `level_shift` | 17.7 |
| q0.15 | 0.61 | 10/500 (2%) | 1510/10540 (14%) | 28% `level_shift` | 19.5 |
| q0.10 | 0.52 | 3/500 (1%) | 2852/12587 (23%) | 38% `level_shift` | 22.2 |
| q0.05 | 0.38 | 0/500 (0%) | 7337/17720 (41%) | 56% `level_shift` | 31.1 |

Same origins (n = 27377): `baseline_linear_7d_gaps` 11.0 d, `baseline_delta_7d_gaps` 13.5 d, `theil_sen_gaps` 8.2 d.

Gate against `baseline_linear_7d`, `baseline_delta_7d`: **inconclusive**.
- inconclusive: inconclusive: false-alert rate 0.207 (95% CI 0.161-0.252) straddles the 0.250 cap on scenario level_shift: run more seeds

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive: false-alert rate 0.207 (95% CI 0.161-0.252) straddles the 0.250 cap on scenario level_shift: run more seeds

## nights_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 31/600 | 57/28710 | 13.1 | 9.4 | n/a | n/a | 1.00 | 0.000 | 5/5 | 489/489 | n/a |
| `baseline_delta_7d` | 31/600 | 53/28710 | 13.6 | 8.9 | n/a | n/a | 1.00 | 0.000 | 7/7 | 489/489 | n/a |
| `baseline_linear_7d_gaps` | 589/600 | 24051/28710 | 12.0 | 6.8 | n/a | n/a | 0.02 | 0.010 | 1090/4227 | 175/489 | 9.9 |
| `baseline_delta_7d_gaps` | 589/600 | 23524/28710 | 13.6 | 8.0 | n/a | n/a | 0.07 | 0.065 | 1590/4432 | 187/489 | 9.4 |
| `theil_sen_14d` | 0/600 | 0/28710 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 489/489 | n/a |
| `theil_sen_gaps` | 588/600 | 24041/28710 | 8.5 | 4.2 | 0.78 | 25.6 | 0.01 | 0.001 | 591/5453 | 61/489 | 13.9 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 120/489 (25%) | 418/4213 (10%) | 19% `level_shift` | 11.0 |
| q0.50 | 0.90 | 84/489 (17%) | 500/4779 (10%) | 20% `level_shift` | 12.4 |
| q0.45 | 0.87 | 76/489 (16%) | 529/4963 (11%) | 21% `level_shift` | 13.0 |
| q0.40 | 0.84 | 67/489 (14%) | 540/5189 (10%) | 21% `level_shift` | 13.3 |
| q0.35 (used) | 0.81 | 61/489 (12%) | 591/5453 (11%) | 22% `level_shift` | 13.9 |
| q0.30 | 0.77 | 56/489 (11%) | 669/5750 (12%) | 22% `level_shift` | 14.5 |
| q0.25 | 0.72 | 50/489 (10%) | 776/6174 (13%) | 24% `level_shift` | 15.5 |
| q0.20 | 0.67 | 42/489 (9%) | 950/6775 (14%) | 25% `level_shift` | 17.0 |
| q0.15 | 0.61 | 34/489 (7%) | 1321/7578 (17%) | 30% `level_shift` | 19.0 |
| q0.10 | 0.52 | 24/489 (5%) | 2293/9031 (25%) | 40% `level_shift` | 22.1 |
| q0.05 | 0.38 | 7/489 (1%) | 5395/12570 (43%) | 56% `level_shift` | 31.1 |

Same origins (n = 19594): `baseline_linear_7d_gaps` 11.8 d, `baseline_delta_7d_gaps` 13.6 d, `theil_sen_gaps` 8.2 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive: false-alert rate 0.219 (95% CI 0.165-0.272) straddles the 0.250 cap on scenario level_shift+nights_off: run more seeds

## weekends_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/600 | 0/26134 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_delta_7d` | 0/600 | 0/26134 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_linear_7d_gaps` | 600/600 | 21056/26134 | 12.8 | 8.0 | n/a | n/a | 0.02 | 0.005 | 818/3520 | 185/500 | 9.2 |
| `baseline_delta_7d_gaps` | 600/600 | 20515/26134 | 13.1 | 7.6 | n/a | n/a | 0.06 | 0.058 | 1347/4096 | 171/500 | 9.3 |
| `theil_sen_14d` | 0/600 | 0/26134 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `theil_sen_gaps` | 600/600 | 20706/26134 | 7.9 | 4.0 | 0.79 | 24.6 | 0.02 | 0.000 | 393/4922 | 42/500 | 13.8 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 102/500 (20%) | 258/3736 (7%) | 20% `level_shift` | 10.3 |
| q0.50 | 0.90 | 65/500 (13%) | 312/4300 (7%) | 21% `level_shift` | 12.7 |
| q0.45 | 0.87 | 55/500 (11%) | 324/4476 (7%) | 21% `level_shift` | 13.0 |
| q0.40 | 0.84 | 50/500 (10%) | 363/4688 (8%) | 22% `level_shift` | 13.3 |
| q0.35 (used) | 0.81 | 42/500 (8%) | 393/4922 (8%) | 22% `level_shift` | 13.8 |
| q0.30 | 0.77 | 35/500 (7%) | 443/5229 (8%) | 23% `level_shift` | 14.3 |
| q0.25 | 0.72 | 30/500 (6%) | 519/5598 (9%) | 24% `level_shift` | 15.1 |
| q0.20 | 0.67 | 17/500 (3%) | 617/6124 (10%) | 25% `level_shift` | 16.8 |
| q0.15 | 0.61 | 5/500 (1%) | 840/6845 (12%) | 28% `level_shift` | 19.6 |
| q0.10 | 0.52 | 2/500 (0%) | 1720/8213 (21%) | 38% `level_shift` | 22.0 |
| q0.05 | 0.38 | 0/500 (0%) | 4613/11433 (40%) | 54% `level_shift` | 31.5 |

Same origins (n = 16911): `baseline_linear_7d_gaps` 12.6 d, `baseline_delta_7d_gaps` 13.2 d, `theil_sen_gaps` 7.6 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive: false-alert rate 0.224 (95% CI 0.172-0.271) straddles the 0.250 cap on scenario level_shift+weekends_off: run more seeds

## five_day_hole

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 600/600 | 29815/39123 | 11.2 | 6.4 | n/a | n/a | 0.13 | 0.006 | 1342/5243 | 207/500 | 9.0 |
| `baseline_delta_7d` | 600/600 | 29177/39123 | 13.8 | 8.6 | n/a | n/a | 0.17 | 0.058 | 2248/5551 | 234/500 | 8.0 |
| `baseline_linear_7d_gaps` | 600/600 | 32899/39123 | 12.2 | 6.8 | n/a | n/a | 0.03 | 0.010 | 1543/5710 | 183/500 | 9.7 |
| `baseline_delta_7d_gaps` | 600/600 | 32140/39123 | 15.4 | 9.4 | n/a | n/a | 0.09 | 0.062 | 2257/5742 | 217/500 | 8.0 |
| `theil_sen_14d` | 600/600 | 23132/39123 | 7.9 | 4.0 | 0.75 | 19.9 | 0.27 | 0.000 | 546/4587 | 196/500 | 10.3 |
| `theil_sen_gaps` | 600/600 | 33121/39123 | 10.4 | 5.8 | 0.74 | 27.7 | 0.02 | 0.004 | 761/6913 | 76/500 | 13.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 144/500 (29%) | 465/5209 (9%) | 15% `level_shift` | 10.7 |
| q0.50 | 0.90 | 109/500 (22%) | 613/5978 (10%) | 18% `level_shift` | 11.7 |
| q0.45 | 0.87 | 98/500 (20%) | 632/6254 (10%) | 18% `level_shift` | 12.2 |
| q0.40 | 0.84 | 85/500 (17%) | 693/6559 (11%) | 19% `level_shift` | 12.5 |
| q0.35 (used) | 0.81 | 76/500 (15%) | 761/6913 (11%) | 20% `level_shift` | 13.0 |
| q0.30 | 0.77 | 62/500 (12%) | 838/7310 (11%) | 21% `level_shift` | 13.8 |
| q0.25 | 0.72 | 51/500 (10%) | 1008/7886 (13%) | 22% `level_shift` | 14.8 |
| q0.20 | 0.67 | 39/500 (8%) | 1185/8596 (14%) | 24% `level_shift` | 16.2 |
| q0.15 | 0.61 | 27/500 (5%) | 1675/9601 (17%) | 29% `level_shift` | 18.2 |
| q0.10 | 0.52 | 12/500 (2%) | 2964/11585 (26%) | 39% `level_shift` | 20.7 |
| q0.05 | 0.38 | 2/500 (0%) | 6759/16403 (41%) | 54% `level_shift` | 28.0 |

Same origins (n = 26851): `baseline_linear_7d_gaps` 11.8 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 10.2 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.708 (95% CI 0.622-0.788) > 0.1 on scenario level_shift+five_day_hole (34 of 48 no-crossing origins)

## laptop

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/600 | 0/18552 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 486/486 | n/a |
| `baseline_delta_7d` | 0/600 | 0/18552 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 486/486 | n/a |
| `baseline_linear_7d_gaps` | 581/600 | 14628/18552 | 13.9 | 8.3 | n/a | n/a | 0.05 | 0.021 | 757/2670 | 221/486 | 9.3 |
| `baseline_delta_7d_gaps` | 578/600 | 14368/18552 | 15.6 | 9.6 | n/a | n/a | 0.09 | 0.051 | 877/2711 | 222/486 | 8.6 |
| `theil_sen_14d` | 0/600 | 0/18552 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 486/486 | n/a |
| `theil_sen_gaps` | 581/600 | 14581/18552 | 9.8 | 5.5 | 0.75 | 26.5 | 0.03 | 0.004 | 338/3344 | 114/486 | 12.8 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 170/486 (35%) | 224/2587 (9%) | 20% `level_shift` | 9.8 |
| q0.50 | 0.90 | 144/486 (30%) | 282/2943 (10%) | 22% `level_shift` | 11.0 |
| q0.45 | 0.87 | 135/486 (28%) | 292/3052 (10%) | 23% `level_shift` | 11.3 |
| q0.40 | 0.84 | 123/486 (25%) | 305/3197 (10%) | 23% `level_shift` | 12.2 |
| q0.35 (used) | 0.81 | 114/486 (23%) | 338/3344 (10%) | 24% `level_shift` | 12.8 |
| q0.30 | 0.77 | 102/486 (21%) | 382/3529 (11%) | 25% `level_shift` | 13.3 |
| q0.25 | 0.72 | 85/486 (17%) | 460/3763 (12%) | 26% `level_shift` | 14.0 |
| q0.20 | 0.67 | 74/486 (15%) | 557/4080 (14%) | 28% `level_shift` | 15.1 |
| q0.15 | 0.61 | 64/486 (13%) | 765/4508 (17%) | 31% `level_shift` | 16.7 |
| q0.10 | 0.52 | 44/486 (9%) | 1362/5375 (25%) | 39% `level_shift` | 20.3 |
| q0.05 | 0.38 | 13/486 (3%) | 3179/7567 (42%) | 53% `level_shift` | 29.0 |

Same origins (n = 11733): `baseline_linear_7d_gaps` 13.6 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 9.6 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **fail**.
- failed: false-crossing rate 0.474 (95% CI 0.241-0.694) > 0.1 on scenario level_shift+laptop (18 of 38 no-crossing origins)
- inconclusive: inconclusive: false-alert rate 0.239 (95% CI 0.180-0.296) straddles the 0.250 cap on scenario level_shift+laptop: run more seeds
- inconclusive: inconclusive: coverage 0.539 (95% CI 0.488-0.591) straddles the 0.5 floor on scenario level_shift+laptop: run more seeds
- inconclusive: inconclusive, point over cap: missed-alert rate 0.235 (95% CI 0.198-0.279) straddles the 20% ceiling: run more seeds

## one_a_day

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/600 | 0/9363 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 293/293 | n/a |
| `baseline_delta_7d` | 0/600 | 0/9363 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 293/293 | n/a |
| `baseline_linear_7d_gaps` | 352/600 | 6296/9363 | 11.7 | 6.2 | n/a | n/a | 0.08 | 0.025 | 446/1506 | 119/293 | 11.0 |
| `baseline_delta_7d_gaps` | 352/600 | 6233/9363 | 12.0 | 6.4 | n/a | n/a | 0.09 | 0.038 | 462/1517 | 122/293 | 11.0 |
| `theil_sen_14d` | 0/600 | 0/9363 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 293/293 | n/a |
| `theil_sen_gaps` | 352/600 | 6326/9363 | 7.1 | 3.3 | 0.79 | 20.6 | 0.05 | 0.000 | 170/1875 | 61/293 | 14.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 88/293 (30%) | 111/1510 (7%) | 16% `level_shift` | 11.0 |
| q0.50 | 0.90 | 77/293 (26%) | 135/1682 (8%) | 18% `level_shift` | 13.0 |
| q0.45 | 0.87 | 71/293 (24%) | 143/1740 (8%) | 18% `level_shift` | 13.0 |
| q0.40 | 0.84 | 66/293 (23%) | 157/1803 (9%) | 18% `level_shift` | 13.5 |
| q0.35 (used) | 0.81 | 61/293 (21%) | 170/1875 (9%) | 19% `level_shift` | 14.0 |
| q0.30 | 0.77 | 55/293 (19%) | 200/1967 (10%) | 20% `level_shift` | 15.0 |
| q0.25 | 0.72 | 47/293 (16%) | 219/2101 (10%) | 21% `level_shift` | 16.0 |
| q0.20 | 0.67 | 37/293 (13%) | 287/2282 (13%) | 24% `level_shift` | 17.0 |
| q0.15 | 0.61 | 31/293 (11%) | 427/2523 (17%) | 28% `level_shift` | 19.0 |
| q0.10 | 0.52 | 24/293 (8%) | 760/2952 (26%) | 38% `level_shift` | 22.5 |
| q0.05 | 0.38 | 13/293 (4%) | 1613/3893 (41%) | 51% `level_shift` | 31.0 |

Same origins (n = 4954): `baseline_linear_7d_gaps` 11.6 d, `baseline_delta_7d_gaps` 12.0 d, `theil_sen_gaps` 6.8 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **inconclusive**.
- inconclusive: inconclusive: false-alert rate 0.189 (95% CI 0.116-0.266) straddles the 0.250 cap on scenario level_shift+one_a_day: run more seeds
- inconclusive: inconclusive, point over cap: missed-alert rate 0.208 (95% CI 0.161-0.255) straddles the 20% ceiling: run more seeds
