# Reclaim 1.4.0, build 21 (`95e1da3`): checklist record

Status: **installed on the owner's PC, never published.** Build 20's record is `RELEASE-1.4.0-BUILD20.md`.

Built and checked on 31 Dec 2026 (IST), one run each unless a row says otherwise. It was built from
`integration/run-2026-12-30`: main plus the ten changes that were open that morning (release PR #336).

| # | Check | Build 21 | Build 20 | Evidence |
|---|---|---|---|---|
| 1 | Built from the release SHA | PASS, `95e1da3`, on the integration branch | `cac8399`, on main | `reclaim-setup.exe.buildsha` |
| 2 | Build completes | PASS, rc 0 | PASS | job `build21-95e1da3` |
| 3 | Version is 1.4.0 | PASS | PASS | installed exe |
| 4 | Bundled models are real files | PASS | PASS | dist |
| 5 | SHA-256 of the installer | `e61f50ad…15a6a2`, 308,156,038 B | 308,116,429 B | `D:\reclaim-build\installers\95e1da3` |
| 6 | Packaged safe-mode smoke | PASS, 14 of 14 | 14 of 14 | `evidence\build21\safe_mode.txt` |
| 7 | Packaged serve smoke | PASS, 13 of 13 | 13 of 13 | `evidence\build21\serve.txt` |
| 8 | Frozen suite on the installed build | PASS: 12 pass, 3 blocked, 0 fail | same | `evidence\build21\frozen21.txt` |
| 9 | In-place upgrade keeps state | PASS: `config.toml` byte for byte the same, all three tasks on, tray back | PASS | `evidence\build21\compare.txt` |
| 10 | Full-profile scan, twice in a row, nothing else of ours running | PASS, 568 s and **472 s**, 2,133,422 entries, 277 unreadable | 837 s and 793 s | job `scan21` |
| 11 | Candidates warm-up | PASS: ready after 816 s, peak 562 MB. A review ran beside it | 1,118 s, 478 MB | job `warm21` |
| 12 | Two-hour soak | PASS: private memory +0.77 MB/h (95% interval 0.56 to 0.98, limit 5), handles +0.8/h (limit 25), threads +0.1/h (limit 5); 12 scans, the server never ended | +0.63 MB/h | job `soak21-2h` |
| 13 | Clean-profile install, first run, uninstall | NOT RUN (owner; put off to the renamed beta build) | NOT RUN | `RELEASE-1.4.0-ROW13.md` |

- Installed `reclaim.exe` SHA-256: `3F8C914AB7941B41AE7317A2E8A9D9F08A6DA3FDF7739305D9721C2DB14A1EDE`.
  Program size without `data\`: 844,323,583 B.
- Before the install all seven CI checks were green on `95e1da3`. The full local suite ran on `4d6a3eb`:
  5,656 passed, 0 failed, 52 skipped. After it only a search text in the installer script and three test
  lines changed.

## Also checked

| Check | Result |
|---|---|
| Rows inside an excluded folder, after the scans | **0** of 2,133,422; 1,086 rows are such a folder itself |
| Tray on the installed build | PASS: private memory 18.9 to 19.5 MB in 120 samples over two hours (limit 25), 0.2 s of processor time in all, working set at most 34 MB (`tray-2h.csv`) |
| The shared Python installation after the build | unchanged |

## Where the faster scan comes from

The code of both builds scanned the real profile on copies of the index, in the turns 20, 21, 21, 20:

| Turn | Code | Wall time | Processor time |
|---|---|---|---|
| 1 | build 20 | 488.8 s | 628.9 s |
| 2 | build 21 | 417.1 s | 534.0 s |
| 3 | build 21 | 386.7 s | 497.9 s |
| 4 | build 20 | 448.5 s | 579.1 s |

- **The Temp clean-up saved the most.** Build 20's code took 696.7 s on 30 December and takes 469 s on
  average now, a third less. In between 5,161 folders were deleted that a test of another project had left.
- **#326 saves another 14%:** 402 s on average against 469 s, with 15% less processor time.
- One pair of turns each way, on a PC in normal use, so the 14% is a rough figure. On a made-up tree with
  eight runs each it was 20%.
