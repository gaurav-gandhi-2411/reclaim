# Days-to-full forecast eval: baselines and the honest reference

Code SHA `36296f8e2b10eb9685b26dbbd421f2c2b24a38d5`, base seed 42. Every number below is over 20 held-out seeds derived from the base seed (listed under Seeds), 6 scenarios each, every series drawing its own start time, disk size (256 GB - 4 TB), starting fill, cadence jitter and dropped samples. The baselines are run through the ship gate as if they were candidates (having no intervals they cannot pass); `theil_sen_14d` is an honest Theil-Sen reference candidate for documentation only: it is not in `src/` and was not tuned on these seeds (its two interval ratios come from the calibration seeds).

Definitions. **Lead time** = crossing minus the start of the final run of alerts (point <= 14 d) that continues to the last origin before the crossing, bridging at most one non-alert day; **missed** = no such run, or one shorter than 7 d; an alert is **false** if no crossing was observed within alert + 7 d, or it precedes the final run. **Coverage** counts a censored origin whose interval ends inside the observed window as a miss and (for a candidate) a missing interval as a miss; a point or upper bound past the 90-day horizon is an abstention, **beyond horizon** counts them. **Abstain near crossing** is measured only on origins whose crossing is within 30 d. Point forecasts are clipped at the horizon before scoring. Origins stop at the first crossing. The Winkler score uses alpha 0.2.

## Scenarios (pooled over the held-out seeds)

| series | forecaster | origins | abstain | abstain near crossing | scored | MAE d | median AE d | coverage | beyond horizon | false crossings | alerts | false alerts | missed | median lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| steady_growth | baseline_linear_7d | 1566 | 0.04 | 0.00 | 1536 | 4.1 | 3.1 | n/a | 33 | 1/4 | 245 | 8 | 0/20 | 11.6 |
| steady_growth | baseline_delta_7d | 1566 | 0.10 | 0.01 | 1535 | 9.9 | 7.0 | n/a | 125 | 0/4 | 254 | 37 | 2/20 | 11.5 |
| steady_growth | theil_sen_14d | 1566 | 0.35 | 0.00 | 1391 | 2.1 | 1.7 | 0.95 | 370 | 0/4 | 248 | 0 | 0/20 | 12.0 |
| steady_with_bursts | baseline_linear_7d | 1698 | 0.18 | 0.03 | 1623 | 13.6 | 10.7 | n/a | 256 | 8/31 | 229 | 61 | 5/20 | 9.1 |
| steady_with_bursts | baseline_delta_7d | 1698 | 0.22 | 0.06 | 1613 | 16.3 | 12.0 | n/a | 308 | 16/31 | 229 | 98 | 10/20 | 7.2 |
| steady_with_bursts | theil_sen_14d | 1698 | 0.42 | 0.05 | 1474 | 12.2 | 10.3 | 0.76 | 500 | 0/31 | 235 | 18 | 6/20 | 9.5 |
| growth_weekly_cleanup | baseline_linear_7d | 1310 | 0.10 | 0.00 | 1290 | 13.6 | 10.2 | n/a | 115 | 0/0 | 222 | 76 | 11/20 | 7.0 |
| growth_weekly_cleanup | baseline_delta_7d | 1310 | 0.11 | 0.05 | 1261 | 11.4 | 6.8 | n/a | 97 | 0/0 | 229 | 53 | 7/20 | 8.8 |
| growth_weekly_cleanup | theil_sen_14d | 1310 | 0.25 | 0.00 | 1150 | 4.5 | 3.8 | 0.93 | 161 | 0/0 | 233 | 7 | 0/20 | 12.0 |
| flat_noise | baseline_linear_7d | 2267 | 0.99 | n/a | 0 | n/a | n/a | n/a | 1117 | 2/2267 | 0 | 0 | 0/0 | n/a |
| flat_noise | baseline_delta_7d | 2267 | 0.86 | n/a | 0 | n/a | n/a | n/a | 805 | 161/2267 | 0 | 0 | 0/0 | n/a |
| flat_noise | theil_sen_14d | 2267 | 1.00 | n/a | 0 | n/a | n/a | n/a | 1084 | 0/2267 | 0 | 0 | 0/0 | n/a |
| level_shift | baseline_linear_7d | 1758 | 0.09 | 0.01 | 1595 | 16.3 | 21.1 | n/a | 11 | 23/30 | 288 | 43 | 0/20 | 12.2 |
| level_shift | baseline_delta_7d | 1758 | 0.11 | 0.02 | 1564 | 17.0 | 14.9 | n/a | 23 | 20/30 | 284 | 80 | 2/20 | 11.2 |
| level_shift | theil_sen_14d | 1758 | 0.20 | 0.04 | 1483 | 16.7 | 26.0 | 0.58 | 85 | 0/30 | 309 | 57 | 0/20 | 11.8 |
| noisy_high_variance | baseline_linear_7d | 1191 | 0.10 | 0.03 | 1168 | 15.8 | 11.0 | n/a | 93 | 0/0 | 147 | 87 | 19/20 | 3.4 |
| noisy_high_variance | baseline_delta_7d | 1191 | 0.31 | 0.24 | 982 | 21.3 | 13.8 | n/a | 162 | 0/0 | 211 | 162 | 20/20 | 3.6 |
| noisy_high_variance | theil_sen_14d | 1191 | 0.26 | 0.00 | 1031 | 8.8 | 7.3 | 0.72 | 144 | 0/0 | 123 | 16 | 14/20 | 4.3 |

## Pooled over every scenario and seed

| series | forecaster | origins | abstain | abstain near crossing | scored | MAE d | median AE d | coverage | beyond horizon | false crossings | alerts | false alerts | missed | median lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| pooled | baseline_linear_7d | 9790 | 0.31 | 0.01 | 7212 | 12.5 | 7.6 | n/a | 1625 | 34/2332 | 1131 | 275 | 35/100 | 9.6 |
| pooled | baseline_delta_7d | 9790 | 0.32 | 0.07 | 6955 | 14.9 | 9.7 | n/a | 1520 | 197/2332 | 1207 | 430 | 41/100 | 9.2 |
| pooled | theil_sen_14d | 9790 | 0.46 | 0.02 | 6529 | 9.2 | 4.6 | 0.78 | 2344 | 0/2332 | 1148 | 98 | 20/100 | 11.2 |

## Reference interval (for the Winkler term)

Better baseline on the calibration seeds: `baseline_linear_7d`; its empirical 10th/90th percentile errors (truth - point) are -23.87 d / +25.80 d over 3622 scored origins. A candidate's mean Winkler score must not exceed this interval's.

## Ship gate verdicts

- `baseline_linear_7d`: ship = **False**
  - refused: 8394 of 8394 estimates carry no interval (every one must)
  - refused: coverage 0.000 outside 0.8+-0.1
  - refused: coverage 0.000 < 0.5 on scenario steady_growth (1505 outcomes): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario steady_with_bursts (1392 outcomes): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario growth_weekly_cleanup (1175 outcomes): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario flat_noise (15 outcomes): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario level_shift (1607 outcomes): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario noisy_high_variance (1075 outcomes): calibrated on average, wrong where it matters
  - refused: Winkler support n=0 < 50: not comparable
  - refused: false-crossing rate 0.258 > 0.1 on scenario steady_with_bursts (8 of 31 no-crossing origins)
  - refused: false-alert rate 0.266 > 0.25 on scenario steady_with_bursts (61 of 229 alerts)
  - refused: false-alert rate 0.342 > 0.25 on scenario growth_weekly_cleanup (76 of 222 alerts)
  - refused: false-crossing rate 0.767 > 0.1 on scenario level_shift (23 of 30 no-crossing origins)
  - refused: false-alert rate 0.592 > 0.25 on scenario noisy_high_variance (87 of 147 alerts)
  - numbers: MAE on common support 12.184; pooled coverage 0.000; countable intervals 6769.000; estimates 8394.000; abstention near crossings 0.014; abstention cap 0.174; missed alerts 35.000; best baseline missed alerts 41.000; median lead d 9.581
  - coverage by scenario: steady_growth 0.00, steady_with_bursts 0.00, growth_weekly_cleanup 0.00, flat_noise 0.00, level_shift 0.00, noisy_high_variance 0.00
- `baseline_delta_7d`: ship = **False**
  - refused: 8138 of 8138 estimates carry no interval (every one must)
  - refused: coverage 0.000 outside 0.8+-0.1
  - refused: coverage 0.000 < 0.5 on scenario steady_growth (1412 outcomes): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario steady_with_bursts (1330 outcomes): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario growth_weekly_cleanup (1164 outcomes): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario flat_noise (328 outcomes): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario level_shift (1564 outcomes): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario noisy_high_variance (820 outcomes): calibrated on average, wrong where it matters
  - refused: MAE 14.86723418672195 d does not beat baseline_linear_7d (12.18406634057314) by 2% on common support
  - refused: Winkler support n=0 < 50: not comparable
  - refused: 41 of 100 crossings missed > best baseline's 35 (no standing alert >= 7 d before the crossing)
  - refused: false-alert rate 0.356 > 0.25 on pooled (430 of 1207 alerts)
  - refused: false-crossing rate 0.516 > 0.1 on scenario steady_with_bursts (16 of 31 no-crossing origins)
  - refused: false-alert rate 0.428 > 0.25 on scenario steady_with_bursts (98 of 229 alerts)
  - refused: false-crossing rate 0.667 > 0.1 on scenario level_shift (20 of 30 no-crossing origins)
  - refused: false-alert rate 0.282 > 0.25 on scenario level_shift (80 of 284 alerts)
  - refused: false-alert rate 0.768 > 0.25 on scenario noisy_high_variance (162 of 211 alerts)
  - numbers: MAE on common support 14.867; pooled coverage 0.000; countable intervals 6618.000; estimates 8138.000; abstention near crossings 0.074; abstention cap 0.114; missed alerts 41.000; best baseline missed alerts 35.000; median lead d 9.164
  - coverage by scenario: steady_growth 0.00, steady_with_bursts 0.00, growth_weekly_cleanup 0.00, flat_noise 0.00, level_shift 0.00, noisy_high_variance 0.00
- `theil_sen_14d`: ship = **True**
  - numbers: MAE on common support 8.964; pooled coverage 0.775; countable intervals 5275.000; estimates 7619.000; mean Winkler 45.711; reference mean Winkler 59.410; abstention near crossings 0.018; abstention cap 0.114; missed alerts 20.000; best baseline missed alerts 35.000; median lead d 11.173
  - coverage by scenario: steady_growth 0.95, steady_with_bursts 0.76, growth_weekly_cleanup 0.93, flat_noise n/a, level_shift 0.58, noisy_high_variance 0.72

## Seeds and per-seed results

Base seed 42. Held-out seeds: 66671486362916, 83977699204245, 18827149575163, 74210814231062, 238290139829848, 53432030618102, 158445978644270, 107187286523760, 103461381048216, 231303347863171, 50221284898565, 169702308158781, 166792744284064, 35792994740092, 132278035244808, 138677809134503, 155038542638859, 274709549289368, 70922445465090, 82931471718588. Calibration seeds (disjoint; reference interval and the honest reference's ratios only): 192177006103991, 232952558244252, 86196561785507, 126544232068714, 264843515929606, 45803140725416, 154572523218503, 109085663015503, 15727716770767, 180623074144390.

| seed | forecaster | scored | MAE d | coverage | Winkler | abstain near | alerts | false alerts | missed | median lead d |
|---|---|---|---|---|---|---|---|---|---|---|
| 66671486362916 | baseline_linear_7d | 348 | 11.9 | n/a | n/a | 0.00 | 64 | 12 | 1/5 | 9.7 |
| 66671486362916 | baseline_delta_7d | 333 | 13.4 | n/a | n/a | 0.06 | 68 | 19 | 1/5 | 12.7 |
| 66671486362916 | theil_sen_14d | 320 | 9.3 | 0.82 | 43.0 | 0.00 | 62 | 0 | 1/5 | 12.7 |
| 83977699204245 | baseline_linear_7d | 367 | 13.0 | n/a | n/a | 0.00 | 54 | 22 | 2/5 | 7.2 |
| 83977699204245 | baseline_delta_7d | 354 | 16.5 | n/a | n/a | 0.07 | 57 | 28 | 2/5 | 8.3 |
| 83977699204245 | theil_sen_14d | 332 | 9.0 | 0.79 | 47.1 | 0.01 | 57 | 2 | 1/5 | 10.8 |
| 18827149575163 | baseline_linear_7d | 362 | 11.3 | n/a | n/a | 0.01 | 49 | 4 | 1/5 | 9.3 |
| 18827149575163 | baseline_delta_7d | 357 | 15.3 | n/a | n/a | 0.06 | 61 | 20 | 2/5 | 9.2 |
| 18827149575163 | theil_sen_14d | 329 | 8.3 | 0.77 | 46.6 | 0.00 | 51 | 1 | 1/5 | 12.2 |
| 74210814231062 | baseline_linear_7d | 368 | 13.0 | n/a | n/a | 0.00 | 57 | 12 | 2/5 | 11.0 |
| 74210814231062 | baseline_delta_7d | 356 | 15.4 | n/a | n/a | 0.05 | 62 | 20 | 3/5 | 7.0 |
| 74210814231062 | theil_sen_14d | 333 | 9.2 | 0.75 | 48.9 | 0.00 | 59 | 0 | 1/5 | 12.0 |
| 238290139829848 | baseline_linear_7d | 370 | 11.5 | n/a | n/a | 0.05 | 53 | 8 | 1/5 | 10.7 |
| 238290139829848 | baseline_delta_7d | 357 | 14.5 | n/a | n/a | 0.11 | 56 | 14 | 1/5 | 9.7 |
| 238290139829848 | theil_sen_14d | 334 | 9.1 | 0.80 | 44.8 | 0.10 | 53 | 6 | 1/5 | 10.7 |
| 53432030618102 | baseline_linear_7d | 377 | 11.8 | n/a | n/a | 0.01 | 46 | 12 | 2/5 | 7.5 |
| 53432030618102 | baseline_delta_7d | 361 | 14.6 | n/a | n/a | 0.05 | 54 | 18 | 3/5 | 7.7 |
| 53432030618102 | theil_sen_14d | 343 | 8.7 | 0.79 | 46.9 | 0.00 | 53 | 2 | 1/5 | 10.2 |
| 158445978644270 | baseline_linear_7d | 347 | 13.3 | n/a | n/a | 0.00 | 63 | 14 | 2/5 | 7.7 |
| 158445978644270 | baseline_delta_7d | 327 | 14.9 | n/a | n/a | 0.08 | 63 | 19 | 2/5 | 7.7 |
| 158445978644270 | theil_sen_14d | 304 | 8.5 | 0.83 | 43.8 | 0.01 | 70 | 9 | 1/5 | 12.7 |
| 107187286523760 | baseline_linear_7d | 367 | 12.8 | n/a | n/a | 0.00 | 53 | 10 | 2/5 | 11.7 |
| 107187286523760 | baseline_delta_7d | 354 | 15.1 | n/a | n/a | 0.07 | 57 | 14 | 1/5 | 10.8 |
| 107187286523760 | theil_sen_14d | 336 | 9.7 | 0.81 | 48.3 | 0.00 | 53 | 9 | 1/5 | 8.8 |
| 103461381048216 | baseline_linear_7d | 355 | 13.2 | n/a | n/a | 0.03 | 66 | 16 | 1/5 | 12.0 |
| 103461381048216 | baseline_delta_7d | 346 | 15.1 | n/a | n/a | 0.06 | 68 | 18 | 1/5 | 10.0 |
| 103461381048216 | theil_sen_14d | 321 | 10.2 | 0.71 | 56.0 | 0.04 | 66 | 13 | 1/5 | 11.0 |
| 231303347863171 | baseline_linear_7d | 380 | 13.2 | n/a | n/a | 0.01 | 56 | 17 | 3/5 | 5.3 |
| 231303347863171 | baseline_delta_7d | 363 | 14.8 | n/a | n/a | 0.10 | 60 | 25 | 3/5 | 5.3 |
| 231303347863171 | theil_sen_14d | 345 | 10.0 | 0.77 | 44.0 | 0.00 | 62 | 2 | 1/5 | 12.0 |
| 50221284898565 | baseline_linear_7d | 341 | 11.8 | n/a | n/a | 0.04 | 65 | 20 | 1/5 | 8.8 |
| 50221284898565 | baseline_delta_7d | 330 | 14.8 | n/a | n/a | 0.11 | 66 | 28 | 3/5 | 6.8 |
| 50221284898565 | theil_sen_14d | 306 | 7.9 | 0.74 | 51.2 | 0.05 | 66 | 15 | 1/5 | 11.5 |
| 169702308158781 | baseline_linear_7d | 364 | 13.3 | n/a | n/a | 0.01 | 47 | 20 | 3/5 | 6.7 |
| 169702308158781 | baseline_delta_7d | 347 | 15.8 | n/a | n/a | 0.08 | 53 | 34 | 4/5 | 5.0 |
| 169702308158781 | theil_sen_14d | 331 | 10.0 | 0.79 | 47.1 | 0.00 | 48 | 8 | 1/5 | 9.2 |
| 166792744284064 | baseline_linear_7d | 387 | 11.9 | n/a | n/a | 0.00 | 54 | 11 | 1/5 | 10.8 |
| 166792744284064 | baseline_delta_7d | 372 | 14.4 | n/a | n/a | 0.07 | 58 | 22 | 2/5 | 10.2 |
| 166792744284064 | theil_sen_14d | 359 | 8.5 | 0.78 | 45.2 | 0.01 | 64 | 5 | 0/5 | 11.5 |
| 35792994740092 | baseline_linear_7d | 351 | 12.6 | n/a | n/a | 0.01 | 55 | 7 | 1/5 | 8.5 |
| 35792994740092 | baseline_delta_7d | 334 | 12.5 | n/a | n/a | 0.07 | 58 | 16 | 1/5 | 9.8 |
| 35792994740092 | theil_sen_14d | 324 | 9.7 | 0.85 | 40.2 | 0.00 | 49 | 1 | 2/5 | 11.2 |
| 132278035244808 | baseline_linear_7d | 340 | 14.4 | n/a | n/a | 0.01 | 57 | 17 | 2/5 | 9.9 |
| 132278035244808 | baseline_delta_7d | 330 | 15.0 | n/a | n/a | 0.05 | 62 | 23 | 2/5 | 10.7 |
| 132278035244808 | theil_sen_14d | 305 | 10.3 | 0.72 | 47.5 | 0.01 | 56 | 3 | 1/5 | 11.0 |
| 138677809134503 | baseline_linear_7d | 386 | 12.5 | n/a | n/a | 0.01 | 50 | 15 | 3/5 | 4.7 |
| 138677809134503 | baseline_delta_7d | 367 | 15.2 | n/a | n/a | 0.10 | 55 | 13 | 2/5 | 11.0 |
| 138677809134503 | theil_sen_14d | 348 | 9.3 | 0.72 | 48.8 | 0.00 | 47 | 3 | 2/5 | 7.8 |
| 155038542638859 | baseline_linear_7d | 356 | 12.1 | n/a | n/a | 0.00 | 62 | 12 | 1/5 | 11.8 |
| 155038542638859 | baseline_delta_7d | 349 | 14.1 | n/a | n/a | 0.03 | 60 | 14 | 1/5 | 10.0 |
| 155038542638859 | theil_sen_14d | 321 | 8.4 | 0.81 | 46.5 | 0.01 | 55 | 5 | 1/5 | 11.0 |
| 274709549289368 | baseline_linear_7d | 336 | 12.3 | n/a | n/a | 0.09 | 71 | 26 | 2/5 | 11.0 |
| 274709549289368 | baseline_delta_7d | 327 | 15.3 | n/a | n/a | 0.14 | 72 | 37 | 3/5 | 5.2 |
| 274709549289368 | theil_sen_14d | 296 | 8.6 | 0.71 | 51.6 | 0.14 | 70 | 13 | 0/5 | 12.0 |
| 70922445465090 | baseline_linear_7d | 327 | 12.6 | n/a | n/a | 0.01 | 45 | 6 | 2/5 | 7.8 |
| 70922445465090 | baseline_delta_7d | 317 | 15.3 | n/a | n/a | 0.07 | 49 | 17 | 2/5 | 8.7 |
| 70922445465090 | theil_sen_14d | 299 | 10.2 | 0.73 | 43.4 | 0.00 | 42 | 1 | 2/5 | 7.8 |
| 82931471718588 | baseline_linear_7d | 383 | 12.3 | n/a | n/a | 0.00 | 64 | 14 | 2/5 | 11.2 |
| 82931471718588 | baseline_delta_7d | 374 | 15.5 | n/a | n/a | 0.06 | 68 | 31 | 2/5 | 9.9 |
| 82931471718588 | theil_sen_14d | 343 | 8.6 | 0.78 | 47.7 | 0.00 | 65 | 0 | 0/5 | 13.0 |

## Real snapshots

- source `growth-copy.sqlite3` (sha256 `59060616623c67569f3774b9491ed24c4575634245e32a30c90ac6c334949939`): 9 points over 46.73 d (1.25 d continuous), C: 74.5% used
- status: **insufficient history: longest continuous history 1.3 d, need >= 7+1; no observed crossing (every origin is right-censored; MAE not computable)**
