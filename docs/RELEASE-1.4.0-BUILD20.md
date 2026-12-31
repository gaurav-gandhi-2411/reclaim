# Reclaim 1.4.0, build 20 (`cac8399`): checklist record

Status: **installed on the owner's PC, never published.** Build 19's record is `RELEASE-1.4.0-BUILD19.md`.

Built on 29 and 30 Dec 2026, checked on 30 Dec 2026 (IST), one run each unless a row says otherwise.

| # | Check | Build 20 | Build 19 | Evidence |
|---|---|---|---|---|
| 1 | Built from the release SHA on `main` | PASS, `cac8399` | `40efd23` | `reclaim-setup.exe.buildsha` |
| 2 | Build completes | PASS, rc 0, ended 30 Dec 05:23 | PASS | job `build20-cac8399` |
| 3 | Version is 1.4.0 | PASS | PASS | installed exe |
| 4 | Bundled models are real files | PASS | PASS | dist |
| 5 | SHA-256 of the installer | `1f724f81…6e97285`, 308,116,429 B | 308,059,848 B | `D:\reclaim-build\installers\cac8399` |
| 6 | Packaged safe-mode smoke | PASS, 14 of 14 | 14 of 14 | `evidence\build20\safe_mode.txt` |
| 7 | Packaged serve smoke | PASS, 13 of 13 | 13 of 13 | `evidence\build20\serve.txt` |
| 8 | Frozen suite on the installed build | PASS: 12 pass, 3 blocked, 0 fail | same | `evidence\build20\frozen20.txt` |
| 9 | In-place upgrade keeps state | PASS. **A task disabled in Windows stayed disabled**, which build 19 got wrong | PASS, except that | `evidence\build20\compare.txt` |
| 10 | Full-profile scan, twice in a row, nothing else running | PASS, 837 s and **793 s**, 2,194,486 entries, 277 unreadable | 1,009 s; alone on the PC 852 s | job `scan20` |
| 11 | Candidates warm-up | PASS: ready after 1,118 s, peak 478 MB. Tests ran beside it part of the time | 985 s, 411 MB | job `warm20` |
| 12 | Two-hour soak | PASS, +0.63 MB/h (95% CI 0.37 to 0.95), limit 5 | +0.42 MB/h | job `soak20-2h` |
| 13 | Clean-profile install, first run, uninstall | NOT RUN (owner; put off to the renamed beta build) | NOT RUN | `RELEASE-1.4.0-ROW13.md` |

- Installed `reclaim.exe` SHA-256: `1B3D8B5EDE269A7FECC568F50D1A836E64AAC178D2E10AD068BB593F92B91100`.
  Program size without `data\`: 844,057,286 B.
- **Row 12:** the slope is an eighth of the limit, and no cycle floor kept rising. 40 of 384 requests did
  not get an answer straight away because a scan ran, which is by design.

## Also checked

| Check | Result |
|---|---|
| Rows inside an excluded folder, after the scans | **0** of 2,194,486; 1,086 rows are such a folder itself |
| Tray on the installed build | PASS: private memory 19.4 MB (limit 25), CPU 0.000%, working set 34 MB (no limit, ADR-0052) |
| The shared Python installation after the build | unchanged: 3,388 files, nothing added |

## Why a scan takes longer than on build 17 (585 s)

It is the PC, not the code.

- The code of build 17 and of build 20 scanned the same made-up tree (62,800 folders, 265,635 files) in
  turns, three runs each with a filled index: 20.3 s and 19.2 s on average.
- The profile has 461,606 folders to visit instead of 374,369, 23% more. Of all folders in the index, 72%
  (346,077 of 483,235) are in the Temp folder, about 161,000 of them left there by one test of another project, most of the rest by test runs and agent sessions.
- Two more scans with a timer in every part, on a copy of the index: 754 s and 740 s. The four walking
  threads together spent, in the second one:

| Part | Thread-seconds |
|---|---|
| Measuring cache folders (`node_modules`, `.venv`, ...) | 563 |
| Listing folders and comparing with the index | 444 |
| Asking git | 83 |
| Writing to the index, with waiting for each other | 74 |
| Checking the exclusions, 1.17 million times | 19 |

Before and after the walk come another 59 s: reading the index 12, the exclusion rows 12, removing what is
gone 22, statistics 13.

The scan is still made faster in #326: a fifth less time on the same tree.
