# Days-to-full forecast eval: baselines and the honest reference

Code SHA `e4626c5da6ead8f5f4473e5e34047a8b93f2a594`, base seed 42. Every number below is over 100 held-out seeds derived from the base seed (listed under Seeds), 6 scenarios each, every series drawing its own start time, disk size (256 GB - 4 TB), starting fill, cadence jitter and dropped samples. The baselines are run through the ship gate as if they were candidates (having no intervals they cannot pass); `theil_sen_14d` is an honest Theil-Sen reference candidate for documentation only: it is not in `src/` and was not tuned on these seeds (its two interval ratios come from the calibration seeds).

Definitions. **Lead time** = crossing minus the start of the final run of alerts (point <= 14 d) that continues to the last origin before the crossing, bridging at most one non-alert day; **missed** = no such run, or one shorter than 7 d; an alert is **false** if no crossing was observed within alert + 7 d, or it precedes the final run. **Coverage** counts a censored origin whose interval ends inside the observed window as a miss and (for a candidate) a missing interval as a miss; a point or upper bound past the 90-day horizon is an abstention, **beyond horizon** counts them. **Abstain near crossing** is measured only on origins whose crossing is within 30 d. Point forecasts are clipped at the horizon before scoring. Origins stop at the first crossing. The Winkler score uses alpha 0.2. A beyond-horizon estimate is excluded from coverage but is still an alert and still in MAE (an estimate with point <= 14 d and an upper bound past the horizon is both). **Verdict outcomes**: each bootstrapped rate (false-crossing, false-alert, missed-alert, per-scenario coverage floor) is judged on a 95% series-cluster bootstrap CI (1000 resamples, RNG seeded from the base seed): FAIL when the whole CI is beyond its cap, PASS when wholly inside, INCONCLUSIVE when it straddles (run more seeds); only an all-PASS verdict ships. The false-alert cap is max(0.25, best baseline in that scope + 0.05).

## Scenarios (pooled over the held-out seeds)

| series | forecaster | origins | abstain | abstain near crossing | scored | MAE d | median AE d | coverage | beyond horizon | false crossings | alerts | false alerts | missed | median lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| steady_growth | baseline_linear_7d | 6173 | 0.02 | 0.00 | 6073 | 3.7 | 2.7 | n/a | 14 | 0/0 | 1227 | 32 | 0/100 | 11.8 |
| steady_growth | baseline_delta_7d | 6173 | 0.06 | 0.00 | 6073 | 9.2 | 5.8 | n/a | 257 | 0/0 | 1248 | 224 | 12/100 | 10.5 |
| steady_growth | theil_sen_14d | 6173 | 0.14 | 0.00 | 5373 | 1.9 | 1.6 | 0.96 | 50 | 0/0 | 1230 | 0 | 0/100 | 11.9 |
| steady_with_bursts | baseline_linear_7d | 7359 | 0.12 | 0.00 | 7227 | 13.4 | 11.2 | n/a | 753 | 9/39 | 1209 | 273 | 24/100 | 9.7 |
| steady_with_bursts | baseline_delta_7d | 7359 | 0.17 | 0.04 | 7182 | 16.2 | 11.6 | n/a | 1133 | 15/39 | 1232 | 457 | 43/100 | 8.0 |
| steady_with_bursts | theil_sen_14d | 7359 | 0.24 | 0.00 | 6559 | 11.2 | 9.8 | 0.68 | 956 | 0/39 | 1174 | 113 | 23/100 | 10.0 |
| growth_weekly_cleanup | baseline_linear_7d | 5381 | 0.07 | 0.00 | 5281 | 12.6 | 9.1 | n/a | 269 | 0/0 | 1093 | 383 | 44/100 | 7.5 |
| growth_weekly_cleanup | baseline_delta_7d | 5381 | 0.07 | 0.02 | 5248 | 10.3 | 6.2 | n/a | 236 | 0/0 | 1124 | 364 | 39/100 | 7.7 |
| growth_weekly_cleanup | theil_sen_14d | 5381 | 0.16 | 0.02 | 4581 | 4.2 | 3.7 | 0.91 | 43 | 0/0 | 1137 | 67 | 3/100 | 11.1 |
| flat_noise | baseline_linear_7d | 9780 | 0.99 | n/a | 0 | n/a | n/a | n/a | 4813 | 14/9780 | 0 | 0 | 0/0 | n/a |
| flat_noise | baseline_delta_7d | 9780 | 0.85 | n/a | 0 | n/a | n/a | n/a | 3274 | 534/9780 | 0 | 0 | 0/0 | n/a |
| flat_noise | theil_sen_14d | 9780 | 1.00 | n/a | 0 | n/a | n/a | n/a | 4494 | 0/9780 | 0 | 0 | 0/0 | n/a |
| level_shift | baseline_linear_7d | 6642 | 0.10 | 0.01 | 6021 | 10.7 | 3.4 | n/a | 19 | 4/6 | 1393 | 160 | 1/100 | 12.1 |
| level_shift | baseline_delta_7d | 6642 | 0.11 | 0.01 | 5981 | 12.6 | 6.7 | n/a | 55 | 3/6 | 1412 | 325 | 5/100 | 11.0 |
| level_shift | theil_sen_14d | 6642 | 0.21 | 0.04 | 5402 | 10.5 | 2.1 | 0.68 | 145 | 0/6 | 1441 | 173 | 0/100 | 12.2 |
| noisy_high_variance | baseline_linear_7d | 4580 | 0.09 | 0.04 | 4458 | 15.7 | 9.8 | n/a | 300 | 0/0 | 670 | 339 | 86/100 | 3.5 |
| noisy_high_variance | baseline_delta_7d | 4580 | 0.28 | 0.24 | 3762 | 19.9 | 11.7 | n/a | 479 | 0/0 | 983 | 766 | 96/100 | 3.0 |
| noisy_high_variance | theil_sen_14d | 4580 | 0.18 | 0.04 | 3780 | 9.3 | 8.3 | 0.71 | 24 | 0/0 | 559 | 49 | 71/100 | 5.2 |

## Pooled over every scenario and seed

| series | forecaster | origins | abstain | abstain near crossing | scored | MAE d | median AE d | coverage | beyond horizon | false crossings | alerts | false alerts | missed | median lead d |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| pooled | baseline_linear_7d | 39915 | 0.30 | 0.01 | 29060 | 11.0 | 6.1 | n/a | 6168 | 27/9825 | 5592 | 1187 | 155/500 | 10.0 |
| pooled | baseline_delta_7d | 39915 | 0.31 | 0.06 | 28246 | 13.3 | 7.9 | n/a | 5434 | 552/9825 | 5999 | 2136 | 195/500 | 9.0 |
| pooled | theil_sen_14d | 39915 | 0.39 | 0.02 | 25695 | 7.6 | 3.8 | 0.79 | 5712 | 0/9825 | 5541 | 402 | 97/500 | 11.2 |

## Reference interval (for the Winkler term)

Better baseline on the calibration seeds: `baseline_linear_7d`; its empirical 10th/90th percentile errors (truth - point) are -22.65 d / +12.40 d over 2963 scored origins. A candidate's mean Winkler score must not exceed this interval's.

## Ship gate verdicts

- `baseline_linear_7d`: ship = **False** (refused)
  - refused: 33963 of 33963 estimates carry no interval (every one must)
  - refused: coverage 0.000 outside 0.8+-0.1
  - refused: Winkler support n=0 < 50: not comparable
  - refused: coverage 0.000 < 0.5 on scenario growth_weekly_cleanup (5012 outcomes, 95% CI 0.000-0.000): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario steady_growth (6059 outcomes, 95% CI 0.000-0.000): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario level_shift (6006 outcomes, 95% CI 0.000-0.000): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario noisy_high_variance (4158 outcomes, 95% CI 0.000-0.000): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario flat_noise (54 outcomes, 95% CI 0.000-0.000): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario steady_with_bursts (6506 outcomes, 95% CI 0.000-0.000): calibrated on average, wrong where it matters
  - refused: missed-alert rate 0.310 (95% CI 0.270-0.354) > the 20% ceiling (155 of 500 crossings missed), whatever the baselines miss
  - inconclusive: false-alert rate 0.350 (95% CI 0.311-0.391) straddles the 0.374 cap on scenario growth_weekly_cleanup: run more seeds
  - inconclusive: false-crossing rate 0.667 (95% CI 0.000-0.800) straddles the 0.1 cap on scenario level_shift: run more seeds
  - inconclusive: false-crossing rate 0.231 (95% CI 0.067-0.389) straddles the 0.1 cap on scenario steady_with_bursts: run more seeds
  - numbers: MAE on common support 10.688; pooled coverage 0.000; countable intervals 27795.000; estimates 33963.000; abstention near crossings 0.011; abstention cap 0.162; missed alerts 155.000; best baseline missed alerts 195.000; median lead d 10.001
  - coverage by scenario: growth_weekly_cleanup 0.00, steady_growth 0.00, level_shift 0.00, noisy_high_variance 0.00, flat_noise 0.00, steady_with_bursts 0.00
  - bootstrapped rates (95% series-cluster CI; cap/floor; outcome):
    - pooled false crossing: 0.003 [0.001, 0.004] over 600 series, must be <= 0.100: **pass**
    - pooled false alert: 0.212 [0.191, 0.234] over 600 series, must be <= 0.406: **pass**
    - scenario growth_weekly_cleanup false alert: 0.350 [0.311, 0.391] over 100 series, must be <= 0.374: **inconclusive**
    - scenario steady_growth false alert: 0.026 [0.016, 0.037] over 100 series, must be <= 0.250: **pass**
    - scenario level_shift false crossing: 0.667 [0.000, 0.800] over 100 series, must be <= 0.100: **inconclusive**
    - scenario level_shift false alert: 0.115 [0.076, 0.153] over 100 series, must be <= 0.280: **pass**
    - scenario noisy_high_variance false alert: 0.506 [0.443, 0.571] over 100 series, must be <= 0.829: **pass**
    - scenario flat_noise false crossing: 0.001 [0.001, 0.002] over 100 series, must be <= 0.100: **pass**
    - scenario steady_with_bursts false crossing: 0.231 [0.067, 0.389] over 100 series, must be <= 0.100: **inconclusive**
    - scenario steady_with_bursts false alert: 0.226 [0.185, 0.266] over 100 series, must be <= 0.421: **pass**
    - scenario growth_weekly_cleanup coverage: 0.000 [0.000, 0.000] over 100 series, must be >= 0.500: **fail**
    - scenario steady_growth coverage: 0.000 [0.000, 0.000] over 100 series, must be >= 0.500: **fail**
    - scenario level_shift coverage: 0.000 [0.000, 0.000] over 100 series, must be >= 0.500: **fail**
    - scenario noisy_high_variance coverage: 0.000 [0.000, 0.000] over 100 series, must be >= 0.500: **fail**
    - scenario flat_noise coverage: 0.000 [0.000, 0.000] over 100 series, must be >= 0.500: **fail**
    - scenario steady_with_bursts coverage: 0.000 [0.000, 0.000] over 100 series, must be >= 0.500: **fail**
    - pooled missed: 0.310 [0.270, 0.354] over 600 series, must be <= 0.200: **fail**
- `baseline_delta_7d`: ship = **False** (refused)
  - refused: 33050 of 33050 estimates carry no interval (every one must)
  - refused: coverage 0.000 outside 0.8+-0.1
  - refused: MAE 13.33172137259509 d does not beat baseline_linear_7d (10.688200195303747) by 2% on common support
  - refused: Winkler support n=0 < 50: not comparable
  - refused: 195 of 500 crossings missed > best baseline's 155 (no standing alert >= 7 d before the crossing)
  - refused: false-alert rate 0.356 (95% CI 0.330-0.382) > 0.262 on pooled (2136 of 5999 alerts)
  - refused: false-alert rate 0.779 (95% CI 0.734-0.822) > 0.556 on scenario noisy_high_variance (766 of 983 alerts)
  - refused: false-crossing rate 0.385 (95% CI 0.200-0.529) > 0.1 on scenario steady_with_bursts (15 of 39 no-crossing origins)
  - refused: false-alert rate 0.371 (95% CI 0.313-0.424) > 0.276 on scenario steady_with_bursts (457 of 1232 alerts)
  - refused: coverage 0.000 < 0.5 on scenario growth_weekly_cleanup (5012 outcomes, 95% CI 0.000-0.000): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario steady_growth (5816 outcomes, 95% CI 0.000-0.000): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario level_shift (5930 outcomes, 95% CI 0.000-0.000): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario noisy_high_variance (3283 outcomes, 95% CI 0.000-0.000): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario flat_noise (1494 outcomes, 95% CI 0.000-0.000): calibrated on average, wrong where it matters
  - refused: coverage 0.000 < 0.5 on scenario steady_with_bursts (6081 outcomes, 95% CI 0.000-0.000): calibrated on average, wrong where it matters
  - refused: missed-alert rate 0.390 (95% CI 0.347-0.434) > the 20% ceiling (195 of 500 crossings missed), whatever the baselines miss
  - inconclusive: false-crossing rate 0.500 (95% CI 0.000-0.600) straddles the 0.1 cap on scenario level_shift: run more seeds
  - inconclusive: false-alert rate 0.230 (95% CI 0.189-0.274) straddles the 0.250 cap on scenario level_shift: run more seeds
  - numbers: MAE on common support 13.332; pooled coverage 0.000; countable intervals 27616.000; estimates 33050.000; abstention near crossings 0.062; abstention cap 0.111; missed alerts 195.000; best baseline missed alerts 155.000; median lead d 9.002
  - coverage by scenario: growth_weekly_cleanup 0.00, steady_growth 0.00, level_shift 0.00, noisy_high_variance 0.00, flat_noise 0.00, steady_with_bursts 0.00
  - bootstrapped rates (95% series-cluster CI; cap/floor; outcome):
    - pooled false crossing: 0.056 [0.050, 0.063] over 600 series, must be <= 0.100: **pass**
    - pooled false alert: 0.356 [0.330, 0.382] over 600 series, must be <= 0.262: **fail**
    - scenario growth_weekly_cleanup false alert: 0.324 [0.286, 0.362] over 100 series, must be <= 0.400: **pass**
    - scenario steady_growth false alert: 0.179 [0.150, 0.210] over 100 series, must be <= 0.250: **pass**
    - scenario level_shift false crossing: 0.500 [0.000, 0.600] over 100 series, must be <= 0.100: **inconclusive**
    - scenario level_shift false alert: 0.230 [0.189, 0.274] over 100 series, must be <= 0.250: **inconclusive**
    - scenario noisy_high_variance false alert: 0.779 [0.734, 0.822] over 100 series, must be <= 0.556: **fail**
    - scenario flat_noise false crossing: 0.055 [0.049, 0.060] over 100 series, must be <= 0.100: **pass**
    - scenario steady_with_bursts false crossing: 0.385 [0.200, 0.529] over 100 series, must be <= 0.100: **fail**
    - scenario steady_with_bursts false alert: 0.371 [0.313, 0.424] over 100 series, must be <= 0.276: **fail**
    - scenario growth_weekly_cleanup coverage: 0.000 [0.000, 0.000] over 100 series, must be >= 0.500: **fail**
    - scenario steady_growth coverage: 0.000 [0.000, 0.000] over 100 series, must be >= 0.500: **fail**
    - scenario level_shift coverage: 0.000 [0.000, 0.000] over 100 series, must be >= 0.500: **fail**
    - scenario noisy_high_variance coverage: 0.000 [0.000, 0.000] over 100 series, must be >= 0.500: **fail**
    - scenario flat_noise coverage: 0.000 [0.000, 0.000] over 100 series, must be >= 0.500: **fail**
    - scenario steady_with_bursts coverage: 0.000 [0.000, 0.000] over 100 series, must be >= 0.500: **fail**
    - pooled missed: 0.390 [0.347, 0.434] over 600 series, must be <= 0.200: **fail**
- `theil_sen_14d`: ship = **False** (INCONCLUSIVE: run more seeds)
  - inconclusive: missed-alert rate 0.194 (95% CI 0.158-0.232) straddles the 20% ceiling: run more seeds
  - numbers: MAE on common support 7.340; pooled coverage 0.787; countable intervals 24477.000; estimates 30189.000; mean Winkler 39.105; reference mean Winkler 54.193; abstention near crossings 0.020; abstention cap 0.111; missed alerts 97.000; best baseline missed alerts 155.000; median lead d 11.158
  - coverage by scenario: growth_weekly_cleanup 0.91, steady_growth 0.96, level_shift 0.68, noisy_high_variance 0.71, flat_noise n/a, steady_with_bursts 0.68
  - bootstrapped rates (95% series-cluster CI; cap/floor; outcome):
    - pooled false crossing: 0.000 [0.000, 0.000] over 600 series, must be <= 0.100: **pass**
    - pooled false alert: 0.073 [0.057, 0.090] over 600 series, must be <= 0.262: **pass**
    - scenario growth_weekly_cleanup false alert: 0.059 [0.044, 0.075] over 100 series, must be <= 0.374: **pass**
    - scenario steady_growth false alert: 0.000 [0.000, 0.000] over 100 series, must be <= 0.250: **pass**
    - scenario level_shift false crossing: 0.000 [0.000, 0.000] over 100 series, must be <= 0.100: **pass**
    - scenario level_shift false alert: 0.120 [0.073, 0.166] over 100 series, must be <= 0.250: **pass**
    - scenario noisy_high_variance false alert: 0.088 [0.043, 0.139] over 100 series, must be <= 0.556: **pass**
    - scenario flat_noise false crossing: 0.000 [0.000, 0.000] over 100 series, must be <= 0.100: **pass**
    - scenario steady_with_bursts false crossing: 0.000 [0.000, 0.000] over 100 series, must be <= 0.100: **pass**
    - scenario steady_with_bursts false alert: 0.096 [0.058, 0.138] over 100 series, must be <= 0.276: **pass**
    - scenario growth_weekly_cleanup coverage: 0.910 [0.902, 0.918] over 100 series, must be >= 0.500: **pass**
    - scenario steady_growth coverage: 0.963 [0.959, 0.967] over 100 series, must be >= 0.500: **pass**
    - scenario level_shift coverage: 0.675 [0.633, 0.716] over 100 series, must be >= 0.500: **pass**
    - scenario noisy_high_variance coverage: 0.707 [0.680, 0.734] over 100 series, must be >= 0.500: **pass**
    - scenario steady_with_bursts coverage: 0.680 [0.662, 0.698] over 100 series, must be >= 0.500: **pass**
    - pooled missed: 0.194 [0.158, 0.232] over 600 series, must be <= 0.200: **inconclusive**

## Seeds and per-seed results

Base seed 42. Held-out seeds: 66671486362916, 83977699204245, 18827149575163, 74210814231062, 238290139829848, 53432030618102, 158445978644270, 107187286523760, 103461381048216, 231303347863171, 50221284898565, 169702308158781, 166792744284064, 35792994740092, 132278035244808, 138677809134503, 155038542638859, 274709549289368, 70922445465090, 82931471718588, 63568530659570, 123141466130502, 123350897118618, 141316858099260, 175861491107953, 269864103364122, 33646526538275, 226924590492085, 126353329924416, 251135751199726, 146568657173631, 220720646417143, 17736431898552, 53041652851266, 99600074723375, 127033992351838, 212981777822100, 23330184244265, 169035714187258, 152512187537830, 7329264527863, 269409259213384, 222306019442248, 275497429165618, 16407257389919, 67516828787761, 36510847425948, 228484966152822, 118060728941185, 164835279770423, 194386143323899, 188053108503072, 47030848788478, 214864544039116, 69774396844702, 211532959474441, 170497525782317, 23543989511136, 302648995567, 37647978208446, 139771887889148, 8611783956573, 120757893534195, 240315187115260, 112760442876738, 6945483263782, 14556242674724, 209906743071831, 104146833590547, 215463837740343, 94290598592170, 4600266338475, 82483629184593, 176200537926519, 6412429529685, 174838470775926, 28357116091817, 268990974507002, 19683864795693, 89553402347239, 153732815568098, 203975266525251, 252074157377630, 48401052745953, 55074667370772, 117977420044691, 205571226921558, 14953271672413, 71522910378183, 102587765113771, 224180179433080, 136186886350393, 257775605263841, 99148566492678, 125592612025671, 33339632451964, 137155933996530, 258878308205969, 29493735187950, 37818929760474. Calibration seeds (disjoint; reference interval and the honest reference's ratios only): 192177006103991, 232952558244252, 86196561785507, 126544232068714, 264843515929606, 45803140725416, 154572523218503, 109085663015503, 15727716770767, 180623074144390.

| seed | forecaster | scored | MAE d | coverage | Winkler | abstain near | alerts | false alerts | missed | median lead d |
|---|---|---|---|---|---|---|---|---|---|---|
| 66671486362916 | baseline_linear_7d | 278 | 10.7 | n/a | n/a | 0.00 | 60 | 9 | 1/5 | 12.0 |
| 66671486362916 | baseline_delta_7d | 266 | 13.3 | n/a | n/a | 0.07 | 66 | 24 | 2/5 | 8.7 |
| 66671486362916 | theil_sen_14d | 244 | 9.4 | 0.72 | 54.6 | 0.01 | 63 | 0 | 1/5 | 12.5 |
| 83977699204245 | baseline_linear_7d | 267 | 8.9 | n/a | n/a | 0.00 | 58 | 20 | 2/5 | 7.3 |
| 83977699204245 | baseline_delta_7d | 257 | 11.2 | n/a | n/a | 0.07 | 59 | 22 | 2/5 | 7.3 |
| 83977699204245 | theil_sen_14d | 232 | 4.6 | 0.85 | 24.9 | 0.00 | 59 | 2 | 1/5 | 12.7 |
| 18827149575163 | baseline_linear_7d | 291 | 11.5 | n/a | n/a | 0.03 | 54 | 17 | 2/5 | 8.8 |
| 18827149575163 | baseline_delta_7d | 288 | 14.6 | n/a | n/a | 0.07 | 61 | 24 | 3/5 | 7.0 |
| 18827149575163 | theil_sen_14d | 257 | 9.5 | 0.69 | 67.1 | 0.08 | 59 | 13 | 1/5 | 11.2 |
| 74210814231062 | baseline_linear_7d | 311 | 12.5 | n/a | n/a | 0.01 | 63 | 10 | 1/5 | 11.3 |
| 74210814231062 | baseline_delta_7d | 300 | 14.3 | n/a | n/a | 0.08 | 72 | 9 | 1/5 | 14.3 |
| 74210814231062 | theil_sen_14d | 277 | 8.9 | 0.72 | 52.4 | 0.00 | 61 | 0 | 1/5 | 12.3 |
| 238290139829848 | baseline_linear_7d | 287 | 10.8 | n/a | n/a | 0.01 | 59 | 8 | 0/5 | 11.2 |
| 238290139829848 | baseline_delta_7d | 280 | 14.4 | n/a | n/a | 0.08 | 57 | 22 | 2/5 | 9.2 |
| 238290139829848 | theil_sen_14d | 253 | 8.7 | 0.73 | 61.0 | 0.05 | 54 | 6 | 1/5 | 11.2 |
| 53432030618102 | baseline_linear_7d | 272 | 8.7 | n/a | n/a | 0.00 | 44 | 7 | 2/5 | 7.8 |
| 53432030618102 | baseline_delta_7d | 259 | 13.6 | n/a | n/a | 0.11 | 54 | 23 | 3/5 | 7.6 |
| 53432030618102 | theil_sen_14d | 237 | 5.2 | 0.89 | 23.8 | 0.00 | 50 | 2 | 1/5 | 9.5 |
| 158445978644270 | baseline_linear_7d | 309 | 13.5 | n/a | n/a | 0.00 | 65 | 20 | 1/5 | 7.3 |
| 158445978644270 | baseline_delta_7d | 294 | 14.7 | n/a | n/a | 0.08 | 68 | 26 | 1/5 | 10.8 |
| 158445978644270 | theil_sen_14d | 275 | 9.2 | 0.75 | 54.1 | 0.00 | 71 | 15 | 1/5 | 12.2 |
| 107187286523760 | baseline_linear_7d | 325 | 10.5 | n/a | n/a | 0.00 | 58 | 16 | 2/5 | 11.7 |
| 107187286523760 | baseline_delta_7d | 314 | 14.3 | n/a | n/a | 0.09 | 61 | 17 | 2/5 | 10.5 |
| 107187286523760 | theil_sen_14d | 291 | 7.1 | 0.80 | 41.3 | 0.00 | 54 | 8 | 1/5 | 10.5 |
| 103461381048216 | baseline_linear_7d | 282 | 11.8 | n/a | n/a | 0.02 | 50 | 15 | 2/5 | 7.7 |
| 103461381048216 | baseline_delta_7d | 272 | 14.3 | n/a | n/a | 0.09 | 58 | 24 | 2/5 | 9.3 |
| 103461381048216 | theil_sen_14d | 248 | 8.6 | 0.80 | 42.4 | 0.00 | 56 | 4 | 1/5 | 11.2 |
| 231303347863171 | baseline_linear_7d | 282 | 10.1 | n/a | n/a | 0.01 | 58 | 20 | 3/5 | 6.0 |
| 231303347863171 | baseline_delta_7d | 273 | 12.9 | n/a | n/a | 0.04 | 63 | 34 | 3/5 | 7.4 |
| 231303347863171 | theil_sen_14d | 249 | 6.2 | 0.87 | 26.3 | 0.00 | 63 | 1 | 1/5 | 12.0 |
| 50221284898565 | baseline_linear_7d | 260 | 9.2 | n/a | n/a | 0.01 | 57 | 12 | 1/5 | 9.2 |
| 50221284898565 | baseline_delta_7d | 252 | 13.6 | n/a | n/a | 0.09 | 60 | 26 | 1/5 | 7.7 |
| 50221284898565 | theil_sen_14d | 226 | 5.7 | 0.82 | 37.7 | 0.00 | 58 | 6 | 1/5 | 11.0 |
| 169702308158781 | baseline_linear_7d | 269 | 11.9 | n/a | n/a | 0.01 | 51 | 8 | 2/5 | 10.0 |
| 169702308158781 | baseline_delta_7d | 260 | 13.0 | n/a | n/a | 0.07 | 52 | 17 | 2/5 | 8.8 |
| 169702308158781 | theil_sen_14d | 234 | 7.8 | 0.86 | 32.0 | 0.03 | 50 | 5 | 1/5 | 10.0 |
| 166792744284064 | baseline_linear_7d | 311 | 9.5 | n/a | n/a | 0.00 | 51 | 6 | 1/5 | 10.8 |
| 166792744284064 | baseline_delta_7d | 302 | 12.2 | n/a | n/a | 0.05 | 58 | 19 | 1/5 | 10.0 |
| 166792744284064 | theil_sen_14d | 277 | 5.5 | 0.83 | 33.9 | 0.00 | 56 | 1 | 0/5 | 11.0 |
| 35792994740092 | baseline_linear_7d | 267 | 10.7 | n/a | n/a | 0.01 | 53 | 9 | 1/5 | 8.0 |
| 35792994740092 | baseline_delta_7d | 263 | 12.1 | n/a | n/a | 0.06 | 57 | 20 | 3/5 | 6.2 |
| 35792994740092 | theil_sen_14d | 233 | 8.2 | 0.81 | 29.4 | 0.07 | 47 | 2 | 1/5 | 8.5 |
| 132278035244808 | baseline_linear_7d | 274 | 12.0 | n/a | n/a | 0.01 | 56 | 5 | 0/5 | 9.8 |
| 132278035244808 | baseline_delta_7d | 269 | 12.8 | n/a | n/a | 0.06 | 63 | 10 | 0/5 | 9.2 |
| 132278035244808 | theil_sen_14d | 240 | 7.9 | 0.77 | 40.5 | 0.00 | 51 | 2 | 0/5 | 8.8 |
| 138677809134503 | baseline_linear_7d | 333 | 11.7 | n/a | n/a | 0.01 | 58 | 21 | 3/5 | 6.5 |
| 138677809134503 | baseline_delta_7d | 322 | 14.6 | n/a | n/a | 0.06 | 61 | 27 | 3/5 | 6.5 |
| 138677809134503 | theil_sen_14d | 299 | 7.8 | 0.80 | 41.4 | 0.00 | 51 | 1 | 2/5 | 11.3 |
| 155038542638859 | baseline_linear_7d | 263 | 11.8 | n/a | n/a | 0.05 | 62 | 20 | 1/5 | 9.0 |
| 155038542638859 | baseline_delta_7d | 256 | 12.0 | n/a | n/a | 0.07 | 73 | 24 | 1/5 | 10.0 |
| 155038542638859 | theil_sen_14d | 230 | 7.8 | 0.72 | 52.4 | 0.04 | 70 | 19 | 1/5 | 11.0 |
| 274709549289368 | baseline_linear_7d | 274 | 9.7 | n/a | n/a | 0.03 | 68 | 20 | 1/5 | 11.0 |
| 274709549289368 | baseline_delta_7d | 268 | 12.7 | n/a | n/a | 0.08 | 69 | 36 | 3/5 | 5.8 |
| 274709549289368 | theil_sen_14d | 242 | 6.1 | 0.78 | 39.3 | 0.06 | 68 | 12 | 0/5 | 10.5 |
| 70922445465090 | baseline_linear_7d | 251 | 10.4 | n/a | n/a | 0.01 | 46 | 15 | 3/5 | 2.5 |
| 70922445465090 | baseline_delta_7d | 249 | 13.2 | n/a | n/a | 0.05 | 44 | 21 | 3/5 | 5.8 |
| 70922445465090 | theil_sen_14d | 220 | 7.3 | 0.77 | 30.7 | 0.05 | 43 | 1 | 2/5 | 11.7 |
| 82931471718588 | baseline_linear_7d | 274 | 8.9 | n/a | n/a | 0.00 | 64 | 4 | 1/5 | 13.0 |
| 82931471718588 | baseline_delta_7d | 267 | 12.1 | n/a | n/a | 0.06 | 64 | 17 | 2/5 | 13.2 |
| 82931471718588 | theil_sen_14d | 239 | 4.3 | 0.89 | 25.3 | 0.02 | 63 | 0 | 0/5 | 12.0 |
| 63568530659570 | baseline_linear_7d | 309 | 11.6 | n/a | n/a | 0.03 | 55 | 13 | 2/5 | 8.0 |
| 63568530659570 | baseline_delta_7d | 297 | 13.5 | n/a | n/a | 0.08 | 64 | 17 | 1/5 | 8.0 |
| 63568530659570 | theil_sen_14d | 278 | 7.8 | 0.77 | 43.4 | 0.00 | 53 | 2 | 1/5 | 12.1 |
| 123141466130502 | baseline_linear_7d | 283 | 8.5 | n/a | n/a | 0.01 | 62 | 6 | 0/5 | 11.5 |
| 123141466130502 | baseline_delta_7d | 276 | 11.9 | n/a | n/a | 0.08 | 71 | 26 | 1/5 | 9.5 |
| 123141466130502 | theil_sen_14d | 248 | 5.6 | 0.84 | 32.3 | 0.05 | 61 | 0 | 0/5 | 11.7 |
| 123350897118618 | baseline_linear_7d | 273 | 10.4 | n/a | n/a | 0.01 | 45 | 14 | 2/5 | 9.2 |
| 123350897118618 | baseline_delta_7d | 268 | 13.5 | n/a | n/a | 0.06 | 56 | 14 | 2/5 | 11.1 |
| 123350897118618 | theil_sen_14d | 239 | 7.4 | 0.82 | 32.6 | 0.00 | 48 | 7 | 2/5 | 8.3 |
| 141316858099260 | baseline_linear_7d | 288 | 10.4 | n/a | n/a | 0.01 | 50 | 10 | 1/5 | 7.7 |
| 141316858099260 | baseline_delta_7d | 272 | 11.8 | n/a | n/a | 0.05 | 58 | 25 | 1/5 | 7.6 |
| 141316858099260 | theil_sen_14d | 254 | 6.4 | 0.80 | 42.5 | 0.00 | 54 | 2 | 1/5 | 10.8 |
| 175861491107953 | baseline_linear_7d | 269 | 10.1 | n/a | n/a | 0.02 | 57 | 3 | 1/5 | 11.2 |
| 175861491107953 | baseline_delta_7d | 262 | 12.5 | n/a | n/a | 0.05 | 62 | 18 | 2/5 | 10.2 |
| 175861491107953 | theil_sen_14d | 234 | 5.6 | 0.83 | 28.3 | 0.00 | 52 | 1 | 1/5 | 9.2 |
| 269864103364122 | baseline_linear_7d | 308 | 12.3 | n/a | n/a | 0.00 | 51 | 12 | 3/5 | 4.8 |
| 269864103364122 | baseline_delta_7d | 294 | 14.0 | n/a | n/a | 0.08 | 50 | 10 | 2/5 | 10.7 |
| 269864103364122 | theil_sen_14d | 274 | 8.1 | 0.78 | 44.1 | 0.00 | 45 | 0 | 2/5 | 11.2 |
| 33646526538275 | baseline_linear_7d | 287 | 9.0 | n/a | n/a | 0.00 | 56 | 12 | 1/5 | 8.5 |
| 33646526538275 | baseline_delta_7d | 275 | 10.9 | n/a | n/a | 0.05 | 64 | 18 | 1/5 | 11.8 |
| 33646526538275 | theil_sen_14d | 256 | 5.4 | 0.90 | 25.6 | 0.00 | 58 | 2 | 0/5 | 10.8 |
| 226924590492085 | baseline_linear_7d | 272 | 9.5 | n/a | n/a | 0.00 | 56 | 10 | 1/5 | 9.3 |
| 226924590492085 | baseline_delta_7d | 262 | 12.5 | n/a | n/a | 0.07 | 65 | 25 | 2/5 | 10.3 |
| 226924590492085 | theil_sen_14d | 238 | 6.6 | 0.77 | 40.2 | 0.00 | 51 | 7 | 1/5 | 9.3 |
| 126353329924416 | baseline_linear_7d | 309 | 11.8 | n/a | n/a | 0.03 | 41 | 8 | 3/5 | 3.8 |
| 126353329924416 | baseline_delta_7d | 303 | 14.5 | n/a | n/a | 0.08 | 45 | 18 | 3/5 | 1.2 |
| 126353329924416 | theil_sen_14d | 279 | 9.4 | 0.77 | 40.8 | 0.00 | 43 | 0 | 2/5 | 12.3 |
| 251135751199726 | baseline_linear_7d | 286 | 13.7 | n/a | n/a | 0.02 | 63 | 24 | 2/5 | 7.5 |
| 251135751199726 | baseline_delta_7d | 283 | 15.0 | n/a | n/a | 0.07 | 61 | 21 | 1/5 | 8.3 |
| 251135751199726 | theil_sen_14d | 252 | 11.7 | 0.62 | 64.2 | 0.06 | 70 | 20 | 0/5 | 9.3 |
| 146568657173631 | baseline_linear_7d | 243 | 9.6 | n/a | n/a | 0.01 | 62 | 6 | 1/5 | 10.3 |
| 146568657173631 | baseline_delta_7d | 239 | 12.2 | n/a | n/a | 0.03 | 68 | 24 | 1/5 | 9.3 |
| 146568657173631 | theil_sen_14d | 209 | 5.4 | 0.80 | 25.1 | 0.01 | 53 | 0 | 1/5 | 11.7 |
| 220720646417143 | baseline_linear_7d | 280 | 9.5 | n/a | n/a | 0.01 | 46 | 5 | 2/5 | 9.3 |
| 220720646417143 | baseline_delta_7d | 273 | 13.3 | n/a | n/a | 0.05 | 56 | 23 | 3/5 | 5.3 |
| 220720646417143 | theil_sen_14d | 245 | 5.8 | 0.86 | 26.1 | 0.03 | 47 | 1 | 1/5 | 9.3 |
| 17736431898552 | baseline_linear_7d | 278 | 9.8 | n/a | n/a | 0.01 | 62 | 13 | 1/5 | 10.5 |
| 17736431898552 | baseline_delta_7d | 269 | 11.5 | n/a | n/a | 0.05 | 70 | 20 | 1/5 | 10.0 |
| 17736431898552 | theil_sen_14d | 250 | 7.0 | 0.79 | 29.9 | 0.07 | 61 | 0 | 1/5 | 13.0 |
| 53041652851266 | baseline_linear_7d | 295 | 10.7 | n/a | n/a | 0.03 | 56 | 6 | 1/5 | 12.3 |
| 53041652851266 | baseline_delta_7d | 290 | 12.5 | n/a | n/a | 0.07 | 54 | 6 | 1/5 | 12.3 |
| 53041652851266 | theil_sen_14d | 262 | 6.9 | 0.83 | 36.4 | 0.05 | 52 | 0 | 1/5 | 11.3 |
| 99600074723375 | baseline_linear_7d | 309 | 13.1 | n/a | n/a | 0.01 | 48 | 9 | 2/5 | 10.9 |
| 99600074723375 | baseline_delta_7d | 301 | 15.9 | n/a | n/a | 0.09 | 61 | 24 | 2/5 | 9.0 |
| 99600074723375 | theil_sen_14d | 276 | 10.8 | 0.68 | 53.8 | 0.03 | 48 | 6 | 2/5 | 11.3 |
| 127033992351838 | baseline_linear_7d | 257 | 9.6 | n/a | n/a | 0.00 | 43 | 6 | 2/5 | 8.0 |
| 127033992351838 | baseline_delta_7d | 255 | 13.4 | n/a | n/a | 0.03 | 43 | 12 | 3/5 | 7.2 |
| 127033992351838 | theil_sen_14d | 222 | 6.0 | 0.78 | 29.1 | 0.05 | 37 | 2 | 2/5 | 8.0 |
| 212981777822100 | baseline_linear_7d | 237 | 8.8 | n/a | n/a | 0.00 | 52 | 4 | 1/5 | 10.7 |
| 212981777822100 | baseline_delta_7d | 227 | 11.8 | n/a | n/a | 0.05 | 52 | 11 | 2/5 | 9.2 |
| 212981777822100 | theil_sen_14d | 202 | 6.1 | 0.87 | 22.6 | 0.00 | 46 | 2 | 1/5 | 8.7 |
| 23330184244265 | baseline_linear_7d | 324 | 11.1 | n/a | n/a | 0.02 | 54 | 5 | 0/5 | 9.0 |
| 23330184244265 | baseline_delta_7d | 314 | 13.9 | n/a | n/a | 0.07 | 61 | 18 | 1/5 | 9.0 |
| 23330184244265 | theil_sen_14d | 289 | 7.1 | 0.83 | 40.5 | 0.00 | 52 | 2 | 1/5 | 9.2 |
| 169035714187258 | baseline_linear_7d | 286 | 12.8 | n/a | n/a | 0.01 | 56 | 14 | 3/5 | 6.2 |
| 169035714187258 | baseline_delta_7d | 283 | 14.4 | n/a | n/a | 0.07 | 64 | 19 | 2/5 | 10.0 |
| 169035714187258 | theil_sen_14d | 253 | 9.8 | 0.70 | 56.6 | 0.02 | 51 | 0 | 2/5 | 12.0 |
| 152512187537830 | baseline_linear_7d | 293 | 11.9 | n/a | n/a | 0.03 | 56 | 6 | 1/5 | 10.7 |
| 152512187537830 | baseline_delta_7d | 282 | 12.5 | n/a | n/a | 0.07 | 59 | 25 | 2/5 | 8.7 |
| 152512187537830 | theil_sen_14d | 258 | 8.9 | 0.72 | 53.5 | 0.05 | 53 | 1 | 0/5 | 9.7 |
| 7329264527863 | baseline_linear_7d | 315 | 11.0 | n/a | n/a | 0.01 | 60 | 7 | 0/5 | 9.7 |
| 7329264527863 | baseline_delta_7d | 301 | 14.2 | n/a | n/a | 0.09 | 60 | 34 | 2/5 | 8.7 |
| 7329264527863 | theil_sen_14d | 280 | 7.5 | 0.83 | 34.4 | 0.00 | 56 | 0 | 0/5 | 11.2 |
| 269409259213384 | baseline_linear_7d | 263 | 11.6 | n/a | n/a | 0.01 | 64 | 18 | 2/5 | 12.7 |
| 269409259213384 | baseline_delta_7d | 254 | 14.1 | n/a | n/a | 0.04 | 57 | 28 | 3/5 | 5.7 |
| 269409259213384 | theil_sen_14d | 228 | 8.8 | 0.71 | 66.0 | 0.08 | 61 | 9 | 0/5 | 10.7 |
| 222306019442248 | baseline_linear_7d | 285 | 13.0 | n/a | n/a | 0.04 | 77 | 32 | 1/5 | 11.0 |
| 222306019442248 | baseline_delta_7d | 277 | 13.3 | n/a | n/a | 0.08 | 78 | 36 | 1/5 | 10.2 |
| 222306019442248 | theil_sen_14d | 251 | 10.5 | 0.62 | 67.8 | 0.09 | 78 | 14 | 1/5 | 13.0 |
| 275497429165618 | baseline_linear_7d | 323 | 11.2 | n/a | n/a | 0.00 | 57 | 12 | 1/5 | 9.7 |
| 275497429165618 | baseline_delta_7d | 315 | 13.7 | n/a | n/a | 0.05 | 67 | 22 | 1/5 | 9.5 |
| 275497429165618 | theil_sen_14d | 289 | 7.5 | 0.81 | 39.7 | 0.00 | 61 | 7 | 0/5 | 11.3 |
| 16407257389919 | baseline_linear_7d | 342 | 10.6 | n/a | n/a | 0.01 | 56 | 15 | 1/5 | 10.0 |
| 16407257389919 | baseline_delta_7d | 333 | 12.7 | n/a | n/a | 0.06 | 58 | 24 | 3/5 | 8.3 |
| 16407257389919 | theil_sen_14d | 308 | 7.0 | 0.77 | 42.2 | 0.00 | 57 | 4 | 1/5 | 12.0 |
| 67516828787761 | baseline_linear_7d | 322 | 12.1 | n/a | n/a | 0.00 | 56 | 15 | 2/5 | 12.2 |
| 67516828787761 | baseline_delta_7d | 311 | 12.4 | n/a | n/a | 0.05 | 59 | 24 | 2/5 | 10.7 |
| 67516828787761 | theil_sen_14d | 288 | 9.3 | 0.77 | 45.7 | 0.00 | 54 | 0 | 1/5 | 11.0 |
| 36510847425948 | baseline_linear_7d | 305 | 11.5 | n/a | n/a | 0.01 | 64 | 11 | 1/5 | 12.3 |
| 36510847425948 | baseline_delta_7d | 292 | 13.4 | n/a | n/a | 0.05 | 64 | 11 | 1/5 | 12.9 |
| 36510847425948 | theil_sen_14d | 271 | 9.0 | 0.80 | 42.1 | 0.05 | 60 | 0 | 0/5 | 11.7 |
| 228484966152822 | baseline_linear_7d | 308 | 10.3 | n/a | n/a | 0.03 | 51 | 11 | 3/5 | 8.7 |
| 228484966152822 | baseline_delta_7d | 294 | 12.9 | n/a | n/a | 0.07 | 51 | 14 | 2/5 | 8.3 |
| 228484966152822 | theil_sen_14d | 274 | 7.2 | 0.81 | 36.6 | 0.00 | 47 | 0 | 2/5 | 12.2 |
| 118060728941185 | baseline_linear_7d | 265 | 10.9 | n/a | n/a | 0.01 | 55 | 3 | 0/5 | 11.8 |
| 118060728941185 | baseline_delta_7d | 253 | 12.2 | n/a | n/a | 0.05 | 59 | 11 | 0/5 | 8.8 |
| 118060728941185 | theil_sen_14d | 230 | 8.2 | 0.89 | 25.4 | 0.05 | 53 | 0 | 0/5 | 10.8 |
| 164835279770423 | baseline_linear_7d | 311 | 11.0 | n/a | n/a | 0.00 | 55 | 9 | 2/5 | 10.2 |
| 164835279770423 | baseline_delta_7d | 306 | 15.0 | n/a | n/a | 0.03 | 58 | 17 | 1/5 | 9.2 |
| 164835279770423 | theil_sen_14d | 277 | 7.4 | 0.78 | 48.6 | 0.00 | 52 | 0 | 1/5 | 11.5 |
| 194386143323899 | baseline_linear_7d | 299 | 12.6 | n/a | n/a | 0.00 | 61 | 14 | 2/5 | 10.8 |
| 194386143323899 | baseline_delta_7d | 290 | 14.6 | n/a | n/a | 0.09 | 61 | 23 | 2/5 | 10.1 |
| 194386143323899 | theil_sen_14d | 265 | 9.2 | 0.70 | 58.2 | 0.00 | 59 | 13 | 2/5 | 9.3 |
| 188053108503072 | baseline_linear_7d | 319 | 11.4 | n/a | n/a | 0.00 | 57 | 9 | 2/5 | 11.0 |
| 188053108503072 | baseline_delta_7d | 309 | 13.0 | n/a | n/a | 0.05 | 65 | 12 | 1/5 | 12.3 |
| 188053108503072 | theil_sen_14d | 285 | 8.7 | 0.82 | 37.1 | 0.00 | 54 | 0 | 1/5 | 12.0 |
| 47030848788478 | baseline_linear_7d | 243 | 9.7 | n/a | n/a | 0.02 | 61 | 13 | 1/5 | 11.5 |
| 47030848788478 | baseline_delta_7d | 237 | 12.0 | n/a | n/a | 0.06 | 63 | 24 | 2/5 | 9.5 |
| 47030848788478 | theil_sen_14d | 209 | 7.2 | 0.72 | 54.0 | 0.11 | 63 | 10 | 1/5 | 10.5 |
| 214864544039116 | baseline_linear_7d | 283 | 10.7 | n/a | n/a | 0.01 | 48 | 7 | 2/5 | 7.5 |
| 214864544039116 | baseline_delta_7d | 276 | 12.9 | n/a | n/a | 0.05 | 52 | 18 | 2/5 | 9.1 |
| 214864544039116 | theil_sen_14d | 249 | 7.4 | 0.80 | 41.1 | 0.00 | 47 | 2 | 1/5 | 7.7 |
| 69774396844702 | baseline_linear_7d | 311 | 12.4 | n/a | n/a | 0.01 | 61 | 9 | 0/5 | 10.7 |
| 69774396844702 | baseline_delta_7d | 299 | 14.6 | n/a | n/a | 0.07 | 60 | 16 | 1/5 | 10.5 |
| 69774396844702 | theil_sen_14d | 282 | 10.1 | 0.67 | 54.8 | 0.02 | 56 | 8 | 1/5 | 8.7 |
| 211532959474441 | baseline_linear_7d | 317 | 13.9 | n/a | n/a | 0.02 | 54 | 18 | 3/5 | 6.7 |
| 211532959474441 | baseline_delta_7d | 311 | 16.8 | n/a | n/a | 0.13 | 59 | 31 | 4/5 | 6.5 |
| 211532959474441 | theil_sen_14d | 283 | 10.1 | 0.68 | 60.9 | 0.05 | 58 | 14 | 1/5 | 7.7 |
| 170497525782317 | baseline_linear_7d | 304 | 11.5 | n/a | n/a | 0.03 | 57 | 8 | 1/5 | 11.7 |
| 170497525782317 | baseline_delta_7d | 300 | 13.2 | n/a | n/a | 0.05 | 59 | 14 | 2/5 | 10.7 |
| 170497525782317 | theil_sen_14d | 271 | 7.0 | 0.84 | 31.1 | 0.00 | 49 | 0 | 1/5 | 11.7 |
| 23543989511136 | baseline_linear_7d | 286 | 11.7 | n/a | n/a | 0.01 | 48 | 14 | 2/5 | 9.7 |
| 23543989511136 | baseline_delta_7d | 280 | 13.2 | n/a | n/a | 0.05 | 55 | 12 | 1/5 | 10.3 |
| 23543989511136 | theil_sen_14d | 251 | 6.9 | 0.81 | 28.3 | 0.00 | 50 | 0 | 1/5 | 11.3 |
| 302648995567 | baseline_linear_7d | 343 | 11.2 | n/a | n/a | 0.01 | 56 | 11 | 1/5 | 11.3 |
| 302648995567 | baseline_delta_7d | 331 | 12.5 | n/a | n/a | 0.07 | 56 | 25 | 3/5 | 8.0 |
| 302648995567 | theil_sen_14d | 313 | 7.2 | 0.89 | 31.9 | 0.00 | 53 | 0 | 0/5 | 11.0 |
| 37647978208446 | baseline_linear_7d | 277 | 8.7 | n/a | n/a | 0.01 | 59 | 10 | 1/5 | 10.2 |
| 37647978208446 | baseline_delta_7d | 273 | 12.5 | n/a | n/a | 0.04 | 65 | 20 | 1/5 | 9.8 |
| 37647978208446 | theil_sen_14d | 244 | 5.9 | 0.87 | 25.2 | 0.00 | 61 | 15 | 1/5 | 11.2 |
| 139771887889148 | baseline_linear_7d | 264 | 9.4 | n/a | n/a | 0.02 | 58 | 15 | 1/5 | 10.0 |
| 139771887889148 | baseline_delta_7d | 259 | 11.8 | n/a | n/a | 0.06 | 59 | 32 | 3/5 | 7.0 |
| 139771887889148 | theil_sen_14d | 229 | 5.8 | 0.86 | 26.1 | 0.05 | 58 | 0 | 1/5 | 12.5 |
| 8611783956573 | baseline_linear_7d | 301 | 11.7 | n/a | n/a | 0.02 | 61 | 3 | 0/5 | 12.2 |
| 8611783956573 | baseline_delta_7d | 290 | 13.2 | n/a | n/a | 0.05 | 66 | 13 | 0/5 | 11.0 |
| 8611783956573 | theil_sen_14d | 267 | 7.4 | 0.87 | 30.4 | 0.00 | 53 | 0 | 1/5 | 11.2 |
| 120757893534195 | baseline_linear_7d | 238 | 9.4 | n/a | n/a | 0.02 | 50 | 6 | 2/5 | 11.5 |
| 120757893534195 | baseline_delta_7d | 231 | 13.2 | n/a | n/a | 0.09 | 59 | 16 | 2/5 | 8.5 |
| 120757893534195 | theil_sen_14d | 203 | 6.3 | 0.81 | 37.4 | 0.12 | 49 | 0 | 1/5 | 11.5 |
| 240315187115260 | baseline_linear_7d | 318 | 11.8 | n/a | n/a | 0.04 | 62 | 19 | 2/5 | 10.7 |
| 240315187115260 | baseline_delta_7d | 310 | 14.6 | n/a | n/a | 0.10 | 66 | 36 | 3/5 | 7.5 |
| 240315187115260 | theil_sen_14d | 290 | 9.5 | 0.69 | 64.2 | 0.04 | 70 | 17 | 0/5 | 8.7 |
| 112760442876738 | baseline_linear_7d | 301 | 10.6 | n/a | n/a | 0.01 | 61 | 12 | 1/5 | 12.2 |
| 112760442876738 | baseline_delta_7d | 293 | 12.2 | n/a | n/a | 0.07 | 61 | 26 | 3/5 | 5.2 |
| 112760442876738 | theil_sen_14d | 268 | 6.5 | 0.80 | 35.2 | 0.00 | 65 | 5 | 0/5 | 11.3 |
| 6945483263782 | baseline_linear_7d | 279 | 11.1 | n/a | n/a | 0.01 | 43 | 9 | 3/5 | 5.7 |
| 6945483263782 | baseline_delta_7d | 270 | 12.2 | n/a | n/a | 0.05 | 55 | 13 | 2/5 | 8.8 |
| 6945483263782 | theil_sen_14d | 244 | 6.6 | 0.80 | 25.9 | 0.01 | 42 | 0 | 3/5 | 6.8 |
| 14556242674724 | baseline_linear_7d | 307 | 16.6 | n/a | n/a | 0.03 | 51 | 9 | 2/5 | 7.2 |
| 14556242674724 | baseline_delta_7d | 298 | 16.5 | n/a | n/a | 0.08 | 49 | 14 | 2/5 | 9.0 |
| 14556242674724 | theil_sen_14d | 273 | 13.4 | 0.62 | 69.1 | 0.05 | 50 | 13 | 2/5 | 9.7 |
| 209906743071831 | baseline_linear_7d | 338 | 12.3 | n/a | n/a | 0.02 | 53 | 7 | 1/5 | 9.0 |
| 209906743071831 | baseline_delta_7d | 323 | 14.2 | n/a | n/a | 0.07 | 55 | 26 | 2/5 | 9.0 |
| 209906743071831 | theil_sen_14d | 304 | 8.0 | 0.80 | 43.3 | 0.00 | 53 | 5 | 1/5 | 11.7 |
| 104146833590547 | baseline_linear_7d | 292 | 13.2 | n/a | n/a | 0.01 | 64 | 19 | 2/5 | 8.5 |
| 104146833590547 | baseline_delta_7d | 279 | 13.7 | n/a | n/a | 0.07 | 67 | 33 | 2/5 | 11.8 |
| 104146833590547 | theil_sen_14d | 258 | 10.8 | 0.68 | 59.1 | 0.01 | 64 | 15 | 2/5 | 11.8 |
| 215463837740343 | baseline_linear_7d | 313 | 11.3 | n/a | n/a | 0.01 | 47 | 12 | 3/5 | 6.8 |
| 215463837740343 | baseline_delta_7d | 305 | 14.0 | n/a | n/a | 0.07 | 56 | 23 | 3/5 | 6.8 |
| 215463837740343 | theil_sen_14d | 279 | 6.2 | 0.85 | 31.4 | 0.00 | 48 | 0 | 1/5 | 11.0 |
| 94290598592170 | baseline_linear_7d | 241 | 12.6 | n/a | n/a | 0.02 | 42 | 13 | 3/5 | 7.2 |
| 94290598592170 | baseline_delta_7d | 234 | 14.3 | n/a | n/a | 0.05 | 54 | 21 | 2/5 | 9.2 |
| 94290598592170 | theil_sen_14d | 209 | 9.7 | 0.67 | 50.0 | 0.01 | 42 | 1 | 2/5 | 10.2 |
| 4600266338475 | baseline_linear_7d | 295 | 10.3 | n/a | n/a | 0.00 | 59 | 10 | 1/5 | 11.0 |
| 4600266338475 | baseline_delta_7d | 284 | 14.0 | n/a | n/a | 0.03 | 64 | 22 | 1/5 | 11.0 |
| 4600266338475 | theil_sen_14d | 261 | 7.4 | 0.80 | 37.1 | 0.00 | 61 | 3 | 0/5 | 11.3 |
| 82483629184593 | baseline_linear_7d | 237 | 7.4 | n/a | n/a | 0.00 | 67 | 17 | 1/5 | 12.3 |
| 82483629184593 | baseline_delta_7d | 232 | 10.7 | n/a | n/a | 0.05 | 66 | 19 | 1/5 | 10.8 |
| 82483629184593 | theil_sen_14d | 202 | 3.7 | 0.84 | 24.5 | 0.01 | 69 | 11 | 1/5 | 12.8 |
| 176200537926519 | baseline_linear_7d | 344 | 11.7 | n/a | n/a | 0.01 | 59 | 21 | 1/5 | 8.7 |
| 176200537926519 | baseline_delta_7d | 331 | 13.6 | n/a | n/a | 0.06 | 65 | 29 | 2/5 | 9.7 |
| 176200537926519 | theil_sen_14d | 314 | 7.9 | 0.77 | 46.7 | 0.00 | 68 | 6 | 0/5 | 12.0 |
| 6412429529685 | baseline_linear_7d | 271 | 9.7 | n/a | n/a | 0.00 | 60 | 15 | 1/5 | 11.5 |
| 6412429529685 | baseline_delta_7d | 267 | 13.9 | n/a | n/a | 0.09 | 64 | 21 | 2/5 | 12.0 |
| 6412429529685 | theil_sen_14d | 236 | 6.7 | 0.80 | 28.1 | 0.04 | 56 | 1 | 0/5 | 12.2 |
| 174838470775926 | baseline_linear_7d | 240 | 10.2 | n/a | n/a | 0.03 | 57 | 21 | 2/5 | 9.6 |
| 174838470775926 | baseline_delta_7d | 230 | 12.7 | n/a | n/a | 0.08 | 62 | 11 | 1/5 | 11.7 |
| 174838470775926 | theil_sen_14d | 208 | 5.6 | 0.83 | 23.3 | 0.05 | 56 | 0 | 1/5 | 12.0 |
| 28357116091817 | baseline_linear_7d | 364 | 11.6 | n/a | n/a | 0.01 | 61 | 10 | 1/5 | 13.2 |
| 28357116091817 | baseline_delta_7d | 358 | 13.3 | n/a | n/a | 0.03 | 62 | 24 | 2/5 | 9.3 |
| 28357116091817 | theil_sen_14d | 332 | 8.4 | 0.80 | 44.8 | 0.00 | 53 | 0 | 0/5 | 10.2 |
| 268990974507002 | baseline_linear_7d | 306 | 11.3 | n/a | n/a | 0.01 | 58 | 15 | 2/5 | 9.3 |
| 268990974507002 | baseline_delta_7d | 293 | 11.1 | n/a | n/a | 0.06 | 63 | 32 | 4/5 | 6.3 |
| 268990974507002 | theil_sen_14d | 271 | 6.8 | 0.84 | 30.4 | 0.00 | 63 | 0 | 1/5 | 11.3 |
| 19683864795693 | baseline_linear_7d | 272 | 11.1 | n/a | n/a | 0.00 | 55 | 8 | 2/5 | 9.8 |
| 19683864795693 | baseline_delta_7d | 262 | 12.7 | n/a | n/a | 0.03 | 64 | 20 | 2/5 | 8.8 |
| 19683864795693 | theil_sen_14d | 238 | 8.3 | 0.75 | 42.4 | 0.01 | 54 | 2 | 1/5 | 10.8 |
| 89553402347239 | baseline_linear_7d | 337 | 10.6 | n/a | n/a | 0.00 | 58 | 9 | 1/5 | 9.0 |
| 89553402347239 | baseline_delta_7d | 328 | 13.6 | n/a | n/a | 0.06 | 65 | 30 | 2/5 | 7.2 |
| 89553402347239 | theil_sen_14d | 303 | 7.8 | 0.78 | 50.4 | 0.00 | 64 | 6 | 1/5 | 10.8 |
| 153732815568098 | baseline_linear_7d | 312 | 10.6 | n/a | n/a | 0.01 | 57 | 7 | 1/5 | 8.2 |
| 153732815568098 | baseline_delta_7d | 309 | 13.5 | n/a | n/a | 0.03 | 60 | 23 | 3/5 | 6.8 |
| 153732815568098 | theil_sen_14d | 282 | 7.4 | 0.83 | 29.2 | 0.00 | 54 | 2 | 1/5 | 10.2 |
| 203975266525251 | baseline_linear_7d | 252 | 11.9 | n/a | n/a | 0.01 | 49 | 6 | 3/5 | 7.0 |
| 203975266525251 | baseline_delta_7d | 246 | 12.1 | n/a | n/a | 0.05 | 49 | 28 | 3/5 | 7.2 |
| 203975266525251 | theil_sen_14d | 216 | 7.0 | 0.79 | 32.1 | 0.05 | 43 | 1 | 2/5 | 8.0 |
| 252074157377630 | baseline_linear_7d | 242 | 10.6 | n/a | n/a | 0.01 | 49 | 20 | 3/5 | 6.7 |
| 252074157377630 | baseline_delta_7d | 235 | 14.1 | n/a | n/a | 0.07 | 54 | 19 | 2/5 | 8.0 |
| 252074157377630 | theil_sen_14d | 208 | 7.7 | 0.78 | 43.3 | 0.03 | 55 | 6 | 1/5 | 12.0 |
| 48401052745953 | baseline_linear_7d | 314 | 11.8 | n/a | n/a | 0.01 | 58 | 16 | 2/5 | 10.7 |
| 48401052745953 | baseline_delta_7d | 311 | 12.2 | n/a | n/a | 0.03 | 68 | 23 | 3/5 | 6.8 |
| 48401052745953 | theil_sen_14d | 280 | 8.8 | 0.79 | 38.7 | 0.03 | 66 | 13 | 2/5 | 9.3 |
| 55074667370772 | baseline_linear_7d | 305 | 10.7 | n/a | n/a | 0.00 | 59 | 14 | 2/5 | 10.7 |
| 55074667370772 | baseline_delta_7d | 297 | 14.1 | n/a | n/a | 0.05 | 63 | 18 | 1/5 | 9.7 |
| 55074667370772 | theil_sen_14d | 271 | 7.4 | 0.82 | 36.4 | 0.00 | 62 | 1 | 1/5 | 12.2 |
| 117977420044691 | baseline_linear_7d | 309 | 10.2 | n/a | n/a | 0.01 | 57 | 12 | 2/5 | 8.8 |
| 117977420044691 | baseline_delta_7d | 301 | 12.4 | n/a | n/a | 0.05 | 58 | 28 | 3/5 | 6.5 |
| 117977420044691 | theil_sen_14d | 275 | 7.1 | 0.76 | 38.9 | 0.00 | 59 | 0 | 1/5 | 12.2 |
| 205571226921558 | baseline_linear_7d | 243 | 10.5 | n/a | n/a | 0.01 | 51 | 5 | 1/5 | 10.2 |
| 205571226921558 | baseline_delta_7d | 240 | 12.8 | n/a | n/a | 0.05 | 58 | 11 | 1/5 | 11.2 |
| 205571226921558 | theil_sen_14d | 208 | 6.2 | 0.81 | 25.8 | 0.06 | 43 | 2 | 1/5 | 9.5 |
| 14953271672413 | baseline_linear_7d | 275 | 10.4 | n/a | n/a | 0.00 | 66 | 19 | 1/5 | 10.8 |
| 14953271672413 | baseline_delta_7d | 271 | 12.4 | n/a | n/a | 0.05 | 66 | 26 | 2/5 | 9.0 |
| 14953271672413 | theil_sen_14d | 240 | 5.5 | 0.86 | 24.1 | 0.03 | 68 | 0 | 0/5 | 12.0 |
| 71522910378183 | baseline_linear_7d | 285 | 10.3 | n/a | n/a | 0.01 | 48 | 13 | 2/5 | 7.7 |
| 71522910378183 | baseline_delta_7d | 278 | 13.3 | n/a | n/a | 0.05 | 56 | 23 | 2/5 | 7.9 |
| 71522910378183 | theil_sen_14d | 251 | 7.1 | 0.81 | 35.9 | 0.01 | 52 | 0 | 1/5 | 10.2 |
| 102587765113771 | baseline_linear_7d | 317 | 9.9 | n/a | n/a | 0.00 | 53 | 13 | 2/5 | 10.6 |
| 102587765113771 | baseline_delta_7d | 310 | 14.6 | n/a | n/a | 0.03 | 53 | 20 | 2/5 | 8.4 |
| 102587765113771 | theil_sen_14d | 282 | 6.1 | 0.82 | 40.5 | 0.00 | 57 | 0 | 0/5 | 10.5 |
| 224180179433080 | baseline_linear_7d | 325 | 9.6 | n/a | n/a | 0.01 | 55 | 14 | 2/5 | 7.8 |
| 224180179433080 | baseline_delta_7d | 321 | 12.3 | n/a | n/a | 0.03 | 47 | 18 | 3/5 | 6.0 |
| 224180179433080 | theil_sen_14d | 292 | 5.5 | 0.83 | 36.5 | 0.01 | 51 | 0 | 1/5 | 11.2 |
| 136186886350393 | baseline_linear_7d | 269 | 12.1 | n/a | n/a | 0.03 | 53 | 16 | 3/5 | 6.0 |
| 136186886350393 | baseline_delta_7d | 266 | 14.4 | n/a | n/a | 0.05 | 63 | 31 | 3/5 | 6.0 |
| 136186886350393 | theil_sen_14d | 237 | 9.4 | 0.65 | 61.3 | 0.07 | 60 | 14 | 2/5 | 12.2 |
| 257775605263841 | baseline_linear_7d | 315 | 11.3 | n/a | n/a | 0.00 | 58 | 11 | 1/5 | 10.2 |
| 257775605263841 | baseline_delta_7d | 311 | 14.3 | n/a | n/a | 0.03 | 70 | 28 | 1/5 | 8.5 |
| 257775605263841 | theil_sen_14d | 281 | 8.4 | 0.77 | 57.9 | 0.04 | 64 | 13 | 1/5 | 11.3 |
| 99148566492678 | baseline_linear_7d | 303 | 12.6 | n/a | n/a | 0.01 | 61 | 18 | 1/5 | 11.6 |
| 99148566492678 | baseline_delta_7d | 295 | 14.3 | n/a | n/a | 0.05 | 61 | 31 | 2/5 | 9.2 |
| 99148566492678 | theil_sen_14d | 269 | 9.6 | 0.69 | 55.2 | 0.00 | 59 | 0 | 1/5 | 12.0 |
| 125592612025671 | baseline_linear_7d | 291 | 10.9 | n/a | n/a | 0.01 | 61 | 17 | 1/5 | 9.5 |
| 125592612025671 | baseline_delta_7d | 284 | 13.0 | n/a | n/a | 0.05 | 58 | 14 | 2/5 | 9.5 |
| 125592612025671 | theil_sen_14d | 257 | 6.5 | 0.79 | 32.5 | 0.02 | 57 | 6 | 1/5 | 11.5 |
| 33339632451964 | baseline_linear_7d | 327 | 9.3 | n/a | n/a | 0.00 | 60 | 11 | 1/5 | 9.7 |
| 33339632451964 | baseline_delta_7d | 319 | 13.4 | n/a | n/a | 0.07 | 63 | 22 | 2/5 | 9.3 |
| 33339632451964 | theil_sen_14d | 293 | 5.4 | 0.88 | 32.4 | 0.00 | 58 | 0 | 0/5 | 11.5 |
| 137155933996530 | baseline_linear_7d | 271 | 9.2 | n/a | n/a | 0.01 | 59 | 12 | 1/5 | 10.7 |
| 137155933996530 | baseline_delta_7d | 265 | 11.9 | n/a | n/a | 0.06 | 59 | 22 | 2/5 | 10.3 |
| 137155933996530 | theil_sen_14d | 237 | 4.5 | 0.91 | 25.3 | 0.00 | 56 | 8 | 1/5 | 10.7 |
| 258878308205969 | baseline_linear_7d | 306 | 12.2 | n/a | n/a | 0.01 | 54 | 8 | 2/5 | 12.4 |
| 258878308205969 | baseline_delta_7d | 299 | 14.0 | n/a | n/a | 0.07 | 55 | 17 | 2/5 | 7.7 |
| 258878308205969 | theil_sen_14d | 273 | 9.2 | 0.76 | 40.5 | 0.00 | 50 | 0 | 1/5 | 12.4 |
| 29493735187950 | baseline_linear_7d | 269 | 10.3 | n/a | n/a | 0.00 | 50 | 4 | 2/5 | 9.2 |
| 29493735187950 | baseline_delta_7d | 262 | 13.4 | n/a | n/a | 0.07 | 53 | 17 | 3/5 | 6.2 |
| 29493735187950 | theil_sen_14d | 234 | 7.2 | 0.80 | 28.7 | 0.03 | 41 | 0 | 2/5 | 8.2 |
| 37818929760474 | baseline_linear_7d | 285 | 13.6 | n/a | n/a | 0.03 | 45 | 7 | 2/5 | 8.2 |
| 37818929760474 | baseline_delta_7d | 271 | 14.8 | n/a | n/a | 0.06 | 53 | 24 | 3/5 | 6.7 |
| 37818929760474 | theil_sen_14d | 251 | 9.9 | 0.70 | 51.2 | 0.00 | 37 | 0 | 2/5 | 7.7 |

## Real snapshots

- source `growth-copy.sqlite3` (sha256 `59060616623c67569f3774b9491ed24c4575634245e32a30c90ac6c334949939`): 9 points over 46.73 d (1.25 d continuous), C: 74.5% used
- status: **insufficient history: longest continuous history 1.3 d, need >= 7+1; no observed crossing (every origin is right-censored; MAE not computable)**
