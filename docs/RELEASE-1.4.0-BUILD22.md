# Reclaim 1.4.0, build 22 (`529ac56`): checklist record

Status: **installed on the owner's PC, never published.** Build 21's record is `RELEASE-1.4.0-BUILD21.md`.

Built on 31 Dec 2026, installed on 1 Jan 2027 at 00:01 (IST). One run each unless a row says otherwise.
Its source has the same content as main at `3d8b698` (release PR #336 merged). New since build 21: the
exclusion fixes #342 and #340; deletes hold each folder while they empty it and never leave it (#339, #341);
the weekly clean no longer hangs when its data folder refuses new files (#337); tests.

| # | Check | Build 22 | Build 21 | Evidence |
|---|---|---|---|---|
| 1 | Built from the release SHA | PASS, `529ac56`, same content as main | `95e1da3` | `reclaim-setup.exe.buildsha` |
| 2 | Build completes | PASS, rc 0 | PASS | job `build22-529ac56` |
| 3 | Version is 1.4.0 | PASS | PASS | installed exe |
| 4 | Bundled models are real files | PASS | PASS | dist |
| 5 | SHA-256 of the installer | `8b81849a…69c6fb`, checked again right before the install | `e61f50ad…15a6a2` | `D:\reclaim-build\installers\529ac56` |
| 6 | Packaged safe-mode smoke | PASS, 14 of 14 | 14 of 14 | `evidence\build22\safe_mode.txt` |
| 7 | Packaged serve smoke | PASS, 13 of 13 | 13 of 13 | `evidence\build22\serve.txt` |
| 8 | Frozen suite on the installed build | PASS: 12 pass, 3 blocked, 0 fail | 12 pass, 3 blocked, 0 fail | `evidence\build22\frozen22.txt` |
| 9 | In-place upgrade keeps state | PASS: `config.toml` byte for byte the same, all three tasks on with the same times, tray back; only `reclaim.exe` and two logs changed | PASS | `evidence\build22\before`, `after` |
| 10 | Full-profile scan, twice in a row | PASS, 578 s and **524 s**, 2,203,914 entries, 277 unreadable. Tests and reviews ran beside both, so the times are not comparable | 568 s and 472 s | job `scan22` |
| 11 | Candidates warm-up | PASS: ready after 1,005 s, peak 661 MB. Two reviews with tests ran beside it | 816 s, 562 MB | job `warm22` |
| 12 | Two-hour soak | PASS: private memory +0.28 MB/h (95% interval 0.14 to 0.41, limit 5), handles +0.1/h (limit 25), threads -0.1/h (limit 5); 12 scans, the server never ended. Tests and reviews ran beside it | +0.77 MB/h | job `soak22-2h` |
| 13 | Clean-profile install, first run, uninstall | NOT RUN (owner; put off to the renamed beta build) | NOT RUN | `RELEASE-1.4.0-ROW13.md` |

- Installed `reclaim.exe` SHA-256: `E0B6D0F2CC422393F5D3102AF0C461E7F55FC33EC95FE0ABCFA539DF6AB6021C`.
  Program size without `data\`: 844,507,035 B.
- To go back: `D:\reclaim-build\installers\95e1da3\reclaim-setup.exe` (build 21).

## Also checked

| Check | Result |
|---|---|
| The exclusion list as this build reads it | seven patterns; all 1,799 recorded excluded paths and `D:\shipdoc` covered |
| Rows inside an excluded folder, after the scans | **0** of 2,203,914; 1,086 rows are such a folder itself |
