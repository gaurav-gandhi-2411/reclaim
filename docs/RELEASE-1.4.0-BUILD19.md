# Reclaim 1.4.0, build 19 (`40efd23`): checklist record

Status: **installed on the owner's PC, never published.** It is main with the weekly release #306 in it.
Build 17's record is `RELEASE-1.4.0-BUILD17.md`; build 18 (`0e45843`) was built and never installed.

Run on 28 and 29 Dec 2026 (IST), one run each.

| # | Check | Build 19 | Build 17 | Evidence |
|---|---|---|---|---|
| 1 | Built from the release SHA on `main` | PASS, `40efd23` | `1aa2e51` | `reclaim-setup.exe.buildsha` |
| 2 | Build completes | PASS, rc 0, ended 28 Dec 20:44 | PASS | job `build19-40efd23` |
| 3 | Version is 1.4.0 | PASS | PASS | installed exe |
| 4 | Bundled models are real files | PASS | PASS | dist |
| 5 | SHA-256 of the installer | `7a54be27…48591a`, 308,059,848 B | 307,586,724 B | `D:\reclaim-build\installers\40efd23` |
| 6 | Packaged safe-mode smoke | PASS, 14 of 14 | 14 of 14 | `evidence\build19-safe-mode.txt` |
| 7 | Packaged serve smoke | PASS, 13 of 13 | 13 of 13 | `evidence\build19-serve.txt` |
| 8 | Frozen suite on the installed build | PASS: 12 pass, 3 blocked, 0 fail | same | `evidence\build19\frozen19.txt` |
| 9 | In-place upgrade keeps state | PASS for settings, exclusions, index, vault and history. **It switched a disabled weekly clean back on**: see below | PASS | `evidence\build19\before`, `after` |
| 10 | Full-profile scan | PASS, 1,009 s, 2,035,430 entries, 277 unreadable | 585 s, 1,939,636 | job `scan19` |
| 11 | Candidates warm-up | PASS, 985 s, peak RSS **411 MB** | 851 s, 1,010 MB | job `warm19` |
| 12 | Two-hour soak | PASS, +0.42 MB/h (95% CI 0.31 to 0.55), limit 5 | −0.11 MB/h | job `soak19-2h` |
| 13 | Clean-profile install, first run, uninstall | NOT RUN (owner; put off to the renamed beta build) | NOT RUN | `RELEASE-1.4.0-ROW13.md` |

- Installed `reclaim.exe` SHA-256: `0C0EF2766EC412F9063A26A9DC880FA9D74B07EFF0B87CDEBB4281A90B132042`.
  Program size without `data\`: 838,550,360 B.
- **Rows 10 and 11 are not a fair speed comparison.** Test runs and agents worked on the PC at the same
  time. Whether build 19 scans more slowly is open.
- **Row 12:** the slope is above zero but a twelfth of the limit, and no cycle floor kept rising. 29 of 384
  requests got "409 busy" while a scan ran, which is by design (build 17: 30).

## Also checked

| Check | Result |
|---|---|
| Rows inside the owner's three excluded projects, after the full scan | **0** of 2,035,430. 2,112 rows are such a folder itself, nearly all of them old test fixtures |
| Duplicate finder, peak Python memory on 400,000 rows | 147 MB, limit 150. It was 507 MB on build 17's code and 122 MB when #302 was measured |
| Tray, after 3 hours | working set **61 MB, over its limit of 50 MB** (ADR-0052); private bytes 19 MB, CPU 0.34 s |

- The duplicate finder passes with 3 MB to spare. The rise from 122 MB is not explained.
- The tray misses its budget as written. The budget stays; the tray has to get smaller.

## Found with this build

An upgrade switched the weekly clean back on after it had been disabled in Task Scheduler. Every install
registered all tasks as enabled. Fixed in #308, which is not in this build: until the next one, a task
disabled in Windows is enabled again by an install.
