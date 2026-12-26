# Reclaim 1.4.0, build 17 (`1aa2e51`): checklist record

Status: **draft only, never published.** The draft GitHub release `v1.4.0` holds this build and no
tag exists. Per roadmap D4 it stays a record and is not published under the name "Reclaim". Build 16's record and the row definitions are in
`RELEASE-1.4.0-CHECKLIST.md`.

Run on 20 Dec 2026 (IST). "Re-read" means the figure was read again from the raw log on 20 Dec by a
second pass. The job states were read again on 26 Dec.

| # | Check | Build 17 | Build 16 | Evidence |
|---|---|---|---|---|
| 1 | Built from the release SHA on `main` | PASS, `1aa2e51` | `4cceeda` | `reclaim-setup.exe.buildsha` |
| 2 | Build completes | PASS, rc 0, ended 07:33:50 | PASS, 2nd attempt | job `build17-1aa2e51` |
| 3 | Version is 1.4.0 | PASS, ProductVersion `1.4.0.0` | PASS | installed exe |
| 4 | Bundled models are real files | PASS | PASS | dist |
| 5 | SHA-256 sidecar | PASS, `c96fc8e4…b583f70`, 307,586,724 B | 307,657,883 B | equals GitHub's own digest of the draft asset |
| 6 | Packaged safe-mode smoke | PASS, 14 of 14 | 14 of 14 | re-read |
| 7 | Packaged serve smoke | PASS, 13 of 13 | 13 of 13 | re-read |
| 8 | Frozen suite on the installed build | PASS: 12 pass, 3 blocked, 0 fail | same | re-read; blocked: 1d hardlink preflight, 1e short-name TEMP, 3b toast by eye |
| 9 | In-place upgrade keeps state | PASS | PASS | `snap_before17`, `snap_after17`, `snap_final17` |
| 10 | Full-profile scan | PASS, 584.91 s, 1,939,636 entries | 739.33 s | job `scan17` |
| 11 | Candidates warm-up | PASS, 851 s, peak RSS 1,010 MB | 852 s, 984 MB | job `warm17` |
| 12 | Two-hour soak | PASS, −0.11 MB/h (95% CI −0.15 to −0.07) | 0.02 MB/h | job `soak17-2h` |
| 13 | Clean-profile install, first run, uninstall | NOT RUN (owner) | NOT RUN | `RELEASE-1.4.0-ROW13.md` |

- Installed `reclaim.exe` SHA-256: `69A09F4334FC0608A8FDF3152C60252B280D28FA8A3503AA7A6FD5DB31905B47`
  (checked again on the installed app on 26 Dec).
- Program size without `data\`: 841,517,311 B. The 864 MB figure quoted earlier included `data\`.
- Build 17 is MIT-licensed. The next build is Apache-2.0 (ADR-0049).

## Vault cost, measured on build 17

Hermetic scratch vault, never the real one. One run each unless a range is given. The file cache was
warm (a cold cache needs admin rights), so real first runs can be slower.

| Operation | Size | Time | Read |
|---|---|---:|---:|
| `recover`, normal vault entries | 6.5 GB | 0.58–0.62 s | 14 KB |
| Dashboard `/api/recovery/status`, normal entries | 6.5 GB | 3–21 ms | n/a |
| Restore (`undo`), any of the three items | 1 GiB, 5 GiB, 20,000 files | 0.60–0.71 s | under 80 KB |
| `recover`, kept copy with a complete original | 1 GiB | 3.1 s | 2x the copy |
| same | 5 GiB | 16.5 s | 2x the copy |
| same | 20,000 files, 82 MB | about 205 s | 164 MB |

The slow case is `recover` comparing a kept copy with its original. #287 fixes it: a plain `recover`
no longer hashes, and only `--compare` / `--compare-all` do. The dashboard never compared.
Raw data: `D:\reclaim-build\evidence\build17\vaultcost_results.jsonl`.
