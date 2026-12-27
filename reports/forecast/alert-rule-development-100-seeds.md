# Forecasts on a PC that is not always on

Code `19c15d16db8102e57532e1ebef7a8aa06fb7211e`, base seed 2, 100 development seeds x 6 disks per setting. With gaps, a forecast is asked for at a snapshot, about once a day. Lowest alert quantile within 22.5% false alerts here: q0.20. MAE is over each forecaster's own answers; the common-support line compares them on the same origins. Baselines have no interval, so coverage is n/a.

## always_on

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 600/600 | 33689/39684 | 11.1 | 6.2 | n/a | n/a | 0.01 | 0.004 | 1403/5685 | 171/500 | 9.7 |
| `baseline_delta_7d` | 600/600 | 32854/39684 | 13.5 | 8.1 | n/a | n/a | 0.06 | 0.063 | 2373/6006 | 216/500 | 8.7 |
| `baseline_linear_7d_gaps` | 600/600 | 33689/39684 | 11.1 | 6.2 | n/a | n/a | 0.01 | 0.004 | 1403/5685 | 171/500 | 9.7 |
| `baseline_delta_7d_gaps` | 600/600 | 32854/39684 | 13.5 | 8.1 | n/a | n/a | 0.06 | 0.063 | 2373/6006 | 216/500 | 8.7 |
| `theil_sen_14d` | 600/600 | 29883/39684 | 7.4 | 3.7 | 0.79 | 20.1 | 0.02 | 0.000 | 423/5631 | 98/500 | 11.2 |
| `theil_sen_gaps` | 600/600 | 33518/39684 | 8.0 | 4.1 | 0.79 | 26.8 | 0.01 | 0.001 | 616/7230 | 62/500 | 13.8 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 98/500 (20%) | 414/5582 (7%) | 11.8% `level_shift` | 11.0 |
| q0.50 | 0.91 | 80/500 (16%) | 506/6283 (8%) | 12.5% `level_shift` | 12.5 |
| q0.45 | 0.89 | 75/500 (15%) | 520/6564 (8%) | 13.0% `level_shift` | 12.8 |
| q0.40 | 0.85 | 68/500 (14%) | 547/6883 (8%) | 13.5% `level_shift` | 13.3 |
| q0.35 (used) | 0.82 | 62/500 (12%) | 616/7230 (9%) | 14.3% `level_shift` | 13.8 |
| q0.30 | 0.78 | 49/500 (10%) | 679/7685 (9%) | 15.5% `level_shift` | 14.5 |
| q0.25 | 0.74 | 31/500 (6%) | 815/8296 (10%) | 16.6% `level_shift` | 15.3 |
| q0.20 | 0.69 | 17/500 (3%) | 971/9046 (11%) | 18.0% `level_shift` | 17.0 |
| q0.15 | 0.63 | 8/500 (2%) | 1317/10092 (13%) | 21.2% `level_shift` | 19.0 |
| q0.10 | 0.54 | 4/500 (1%) | 2349/11966 (20%) | 31.7% `level_shift` | 21.8 |
| q0.05 | 0.40 | 1/500 (0%) | 6270/16620 (38%) | 50.4% `level_shift` | 29.0 |

Same origins (n = 27642): `baseline_linear_7d_gaps` 10.8 d, `baseline_delta_7d_gaps` 13.5 d, `theil_sen_gaps` 7.8 d.

Gate against `baseline_linear_7d`, `baseline_delta_7d`: **ship**.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.

## nights_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 61/600 | 114/39734 | 13.1 | 7.2 | n/a | n/a | 1.00 | 0.000 | 14/15 | 500/500 | 0.8 |
| `baseline_delta_7d` | 57/600 | 106/39734 | 12.9 | 8.5 | n/a | n/a | 1.00 | 0.000 | 18/19 | 500/500 | 0.8 |
| `baseline_linear_7d_gaps` | 600/600 | 34271/39734 | 11.9 | 6.7 | n/a | n/a | 0.02 | 0.009 | 1621/5908 | 168/500 | 10.1 |
| `baseline_delta_7d_gaps` | 600/600 | 33428/39734 | 13.4 | 8.0 | n/a | n/a | 0.06 | 0.064 | 2501/6329 | 190/500 | 9.6 |
| `theil_sen_14d` | 1/600 | 1/39734 | 7.5 | 7.5 | 1.00 | 50.7 | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `theil_sen_gaps` | 600/600 | 34192/39734 | 8.2 | 4.1 | 0.79 | 27.2 | 0.01 | 0.001 | 742/7447 | 48/500 | 14.2 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 90/500 (18%) | 414/5807 (7%) | 13.7% `noisy_high_variance` | 11.8 |
| q0.50 | 0.91 | 66/500 (13%) | 544/6514 (8%) | 13.0% `noisy_high_variance` | 12.8 |
| q0.45 | 0.89 | 58/500 (12%) | 595/6768 (9%) | 13.9% `noisy_high_variance` | 13.2 |
| q0.40 | 0.85 | 53/500 (11%) | 660/7087 (9%) | 14.3% `level_shift` | 13.8 |
| q0.35 (used) | 0.82 | 48/500 (10%) | 742/7447 (10%) | 15.3% `steady_with_bursts` | 14.2 |
| q0.30 | 0.78 | 39/500 (8%) | 826/7867 (10%) | 16.7% `steady_with_bursts` | 14.8 |
| q0.25 | 0.74 | 30/500 (6%) | 926/8456 (11%) | 17.1% `steady_with_bursts` | 16.0 |
| q0.20 | 0.69 | 22/500 (4%) | 1145/9260 (12%) | 19.5% `steady_with_bursts` | 17.7 |
| q0.15 | 0.63 | 15/500 (3%) | 1500/10270 (15%) | 22.4% `level_shift` | 19.7 |
| q0.10 | 0.54 | 5/500 (1%) | 2643/12088 (22%) | 33.0% `level_shift` | 22.0 |
| q0.05 | 0.40 | 0/500 (0%) | 6570/16723 (39%) | 50.6% `level_shift` | 29.8 |

Same origins (n = 28137): `baseline_linear_7d_gaps` 11.6 d, `baseline_delta_7d_gaps` 13.4 d, `theil_sen_gaps` 8.0 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.

## weekends_off

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/600 | 0/28680 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_delta_7d` | 0/600 | 0/28680 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_linear_7d_gaps` | 600/600 | 23074/28680 | 12.4 | 7.5 | n/a | n/a | 0.03 | 0.005 | 975/4055 | 160/500 | 9.0 |
| `baseline_delta_7d_gaps` | 600/600 | 22622/28680 | 13.4 | 7.9 | n/a | n/a | 0.07 | 0.047 | 1423/4363 | 163/500 | 9.0 |
| `theil_sen_14d` | 0/600 | 0/28680 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `theil_sen_gaps` | 600/600 | 22778/28680 | 7.4 | 3.8 | 0.79 | 25.6 | 0.02 | 0.001 | 338/5319 | 37/500 | 13.9 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 84/500 (17%) | 212/4190 (5%) | 14.0% `level_shift` | 10.8 |
| q0.50 | 0.91 | 59/500 (12%) | 270/4686 (6%) | 15.2% `level_shift` | 11.8 |
| q0.45 | 0.89 | 50/500 (10%) | 283/4860 (6%) | 15.6% `level_shift` | 12.7 |
| q0.40 | 0.85 | 41/500 (8%) | 309/5071 (6%) | 16.2% `level_shift` | 13.3 |
| q0.35 (used) | 0.82 | 37/500 (7%) | 338/5319 (6%) | 16.9% `level_shift` | 13.9 |
| q0.30 | 0.78 | 31/500 (6%) | 380/5620 (7%) | 17.9% `level_shift` | 14.5 |
| q0.25 | 0.74 | 23/500 (5%) | 458/6034 (8%) | 19.7% `level_shift` | 15.3 |
| q0.20 | 0.69 | 15/500 (3%) | 604/6620 (9%) | 21.4% `level_shift` | 17.2 |
| q0.15 | 0.63 | 7/500 (1%) | 811/7359 (11%) | 24.1% `level_shift` | 18.8 |
| q0.10 | 0.54 | 2/500 (0%) | 1548/8588 (18%) | 32.8% `level_shift` | 21.7 |
| q0.05 | 0.40 | 0/500 (0%) | 4406/11766 (37%) | 49.4% `level_shift` | 29.0 |

Same origins (n = 18648): `baseline_linear_7d_gaps` 12.1 d, `baseline_delta_7d_gaps` 13.5 d, `theil_sen_gaps` 7.2 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.

## five_day_hole

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 600/600 | 30667/39279 | 11.2 | 6.5 | n/a | n/a | 0.13 | 0.009 | 1389/5181 | 218/500 | 9.0 |
| `baseline_delta_7d` | 600/600 | 29841/39279 | 13.7 | 8.6 | n/a | n/a | 0.17 | 0.059 | 2266/5464 | 250/500 | 8.3 |
| `baseline_linear_7d_gaps` | 600/600 | 33780/39279 | 12.2 | 6.8 | n/a | n/a | 0.04 | 0.013 | 1539/5672 | 186/500 | 9.3 |
| `baseline_delta_7d_gaps` | 600/600 | 32883/39279 | 15.3 | 9.5 | n/a | n/a | 0.09 | 0.062 | 2288/5687 | 229/500 | 8.5 |
| `theil_sen_14d` | 600/600 | 23990/39279 | 7.7 | 4.0 | 0.76 | 20.7 | 0.26 | 0.001 | 607/4551 | 198/500 | 10.8 |
| `theil_sen_gaps` | 600/600 | 33938/39279 | 10.1 | 5.6 | 0.74 | 29.3 | 0.01 | 0.005 | 664/6723 | 79/500 | 13.5 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 134/500 (27%) | 414/5178 (8%) | 11.0% `level_shift` | 10.8 |
| q0.50 | 0.91 | 110/500 (22%) | 537/5865 (9%) | 13.1% `noisy_high_variance` | 12.2 |
| q0.45 | 0.89 | 102/500 (20%) | 572/6094 (9%) | 12.8% `steady_with_bursts` | 12.5 |
| q0.40 | 0.85 | 87/500 (17%) | 613/6398 (10%) | 13.3% `steady_with_bursts` | 13.0 |
| q0.35 (used) | 0.82 | 79/500 (16%) | 664/6723 (10%) | 14.3% `level_shift` | 13.5 |
| q0.30 | 0.78 | 64/500 (13%) | 731/7147 (10%) | 15.3% `level_shift` | 14.0 |
| q0.25 | 0.74 | 46/500 (9%) | 912/7675 (12%) | 16.8% `level_shift` | 14.8 |
| q0.20 | 0.69 | 40/500 (8%) | 1123/8341 (13%) | 18.7% `level_shift` | 16.0 |
| q0.15 | 0.63 | 27/500 (5%) | 1492/9291 (16%) | 22.4% `level_shift` | 18.0 |
| q0.10 | 0.54 | 17/500 (3%) | 2572/11042 (23%) | 32.3% `level_shift` | 20.8 |
| q0.05 | 0.40 | 2/500 (0%) | 5985/15477 (39%) | 48.7% `level_shift` | 27.3 |

Same origins (n = 27561): `baseline_linear_7d_gaps` 11.7 d, `baseline_delta_7d_gaps` 15.1 d, `theil_sen_gaps` 9.9 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.

## laptop

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/600 | 0/28637 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_delta_7d` | 0/600 | 0/28637 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_linear_7d_gaps` | 600/600 | 22695/28637 | 14.0 | 8.5 | n/a | n/a | 0.06 | 0.022 | 1338/4209 | 193/500 | 9.1 |
| `baseline_delta_7d_gaps` | 600/600 | 22240/28637 | 15.6 | 9.5 | n/a | n/a | 0.10 | 0.048 | 1495/4189 | 201/500 | 8.3 |
| `theil_sen_14d` | 0/600 | 0/28637 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `theil_sen_gaps` | 600/600 | 22627/28637 | 9.2 | 5.4 | 0.76 | 27.3 | 0.02 | 0.003 | 382/4795 | 67/500 | 13.2 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 125/500 (25%) | 238/3770 (6%) | 14.2% `level_shift` | 10.3 |
| q0.50 | 0.91 | 90/500 (18%) | 301/4220 (7%) | 15.8% `level_shift` | 11.3 |
| q0.45 | 0.89 | 85/500 (17%) | 321/4375 (7%) | 16.5% `level_shift` | 11.6 |
| q0.40 | 0.85 | 77/500 (15%) | 341/4575 (7%) | 17.0% `level_shift` | 12.4 |
| q0.35 (used) | 0.82 | 67/500 (13%) | 382/4795 (8%) | 17.8% `level_shift` | 13.2 |
| q0.30 | 0.78 | 63/500 (13%) | 449/5067 (9%) | 18.3% `level_shift` | 14.0 |
| q0.25 | 0.74 | 50/500 (10%) | 562/5455 (10%) | 20.3% `level_shift` | 14.3 |
| q0.20 | 0.69 | 36/500 (7%) | 697/5930 (12%) | 21.5% `level_shift` | 15.4 |
| q0.15 | 0.63 | 22/500 (4%) | 972/6644 (15%) | 25.4% `level_shift` | 17.4 |
| q0.10 | 0.54 | 12/500 (2%) | 1730/7951 (22%) | 33.9% `level_shift` | 21.2 |
| q0.05 | 0.40 | 0/500 (0%) | 4363/11197 (39%) | 48.7% `level_shift` | 28.4 |

Same origins (n = 18177): `baseline_linear_7d_gaps` 13.6 d, `baseline_delta_7d_gaps` 15.3 d, `theil_sen_gaps` 8.9 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.

## one_a_day

| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d | abstain near | false crossing | false alerts | missed | lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `baseline_linear_7d` | 0/600 | 0/39891 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_delta_7d` | 0/600 | 0/39891 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `baseline_linear_7d_gaps` | 600/600 | 27874/39891 | 12.0 | 6.7 | n/a | n/a | 0.07 | 0.030 | 2250/6545 | 163/500 | 10.0 |
| `baseline_delta_7d_gaps` | 600/600 | 27598/39891 | 11.9 | 6.6 | n/a | n/a | 0.08 | 0.036 | 2442/6692 | 152/500 | 11.0 |
| `theil_sen_14d` | 0/600 | 0/39891 | n/a | n/a | n/a | n/a | 1.00 | 0.000 | 0/0 | 500/500 | n/a |
| `theil_sen_gaps` | 600/600 | 27887/39891 | 6.8 | 3.2 | 0.81 | 21.9 | 0.04 | 0.000 | 635/7974 | 29/500 | 15.0 |

| alert goes by | x point | missed | false alerts | worst scenario | median lead d |
|---|---|---|---|---|---|
| point | 1.00 | 55/500 (11%) | 476/6382 (7%) | 14.7% `level_shift` | 13.0 |
| q0.50 | 0.91 | 42/500 (8%) | 520/7101 (7%) | 15.7% `level_shift` | 14.0 |
| q0.45 | 0.89 | 37/500 (7%) | 518/7345 (7%) | 16.2% `level_shift` | 14.0 |
| q0.40 | 0.85 | 34/500 (7%) | 565/7649 (7%) | 16.5% `level_shift` | 15.0 |
| q0.35 (used) | 0.82 | 29/500 (6%) | 635/7974 (8%) | 17.1% `level_shift` | 15.0 |
| q0.30 | 0.78 | 22/500 (4%) | 735/8425 (9%) | 18.3% `level_shift` | 16.0 |
| q0.25 | 0.74 | 17/500 (3%) | 921/8981 (10%) | 19.7% `level_shift` | 17.0 |
| q0.20 | 0.69 | 13/500 (3%) | 1197/9703 (12%) | 21.7% `level_shift` | 19.0 |
| q0.15 | 0.63 | 10/500 (2%) | 1709/10691 (16%) | 26.2% `level_shift` | 20.0 |
| q0.10 | 0.54 | 6/500 (1%) | 2985/12401 (24%) | 35.2% `level_shift` | 23.0 |
| q0.05 | 0.40 | 1/500 (0%) | 6518/16329 (40%) | 48.5% `level_shift` | 30.5 |

Same origins (n = 22432): `baseline_linear_7d_gaps` 11.8 d, `baseline_delta_7d_gaps` 11.8 d, `theil_sen_gaps` 6.5 d.

Gate against `baseline_linear_7d_gaps`, `baseline_delta_7d_gaps`: **ship**.
