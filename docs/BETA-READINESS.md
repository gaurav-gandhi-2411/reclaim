# Beta readiness

What must be true before the first public beta under the new name. Written 27 Dec 2026 against main
`0e45843`, brought up to date on 1 Jan 2027 with build 22 (`529ac56`) installed. Update the row when its state changes; a row is DONE only with evidence next to it.

The plan behind it is `docs/specs/product-roadmap.md` (3a to 3c). Nothing is released, bought,
registered or posted from this list without the owner.

**Today (2 Jan 2027): 18 done, 15 open.** Ten of the open ones need a decision or an action by the
owner: 5, 6, 7, 15, 25, 26, 28, 29, 30 and 33. For 7, 26, 28 and 29 that is only to approve a drafted
text; for 33 it is the merge of the release PR.

## 1. Name and identity

| # | Must be true | State | Evidence, or what is missing | Owner needed |
|---|---|---|---|---|
| 1 | The final name is chosen after a knock-out search | DONE | Chosen by the owner on 29 Dec 2026 with its known trademark risks, and searched again the same day. It stays private until the owner says otherwise | |
| 2 | Domains are bought | OPEN | On purpose, confirmed 29 Dec 2026: not before the validation passes. The beta runs on GitHub Pages | Not for the beta |
| 3 | A logo and look of its own: app, tray, favicon, header, social picture, landing page | OPEN | Decided 30 Dec 2026: today's mark, colours and layout stay, with a light polish. Applied on a private branch: app, tray with three shapes that differ without colour, favicon, header, installer, social picture and a landing page draft. A packaged test build with it was installed beside the app on 31 Dec and checked. It goes live with the rename | No |
| 4 | The interface takes its name from one place | DONE | Commands, installer and identifiers (#315, #318), messages (#325), and the dashboard page since #334 (`8edfc4e`, 31 Dec). A test fails when a text spells the name out | |
| 5 | An installed copy moves to the new name with no lost data and nothing left behind | OPEN | Written and switched off, on a private branch. Three data-safety reviews are done and their findings fixed. Proven on 29 Dec 2026 with real test installs under made-up names: upgrade, repeat, way back, upgrade again, uninstall (65 checks), and uninstall followed by a new install (10 checks). Cleans made by builds 17, 18, 19 and main restore and purge as before. The same with real packaged builds on 31 Dec: 106 of 106 checks, and 26 of 26 for rare setups. Missing: a start that is really elevated (one click by the owner), the fixes of #344 on that branch, and the merge once the name is public | Yes: one click |
| 6 | The GitHub repository has the new name | OPEN | Waits for 1 and 5. GitHub forwards old links | Yes: rename |
| 7 | The old public download no longer competes with the beta | OPEN | Version 1.3.0 (25 Jul 2026) is still "Latest" under the old name. Decided 27 Dec 2026: it stays, with an "outdated" note in its text. A draft of 31 Dec waits for the owner's approval | Yes: approve the text |

## 2. Safety

| # | Must be true | State | Evidence, or what is missing | Owner needed |
|---|---|---|---|---|
| 8 | Nothing runs without the exclusion list | DONE | ADR-0054, #295 in `4412f6e` | |
| 9 | A scan does not look inside an excluded folder | DONE | ADR-0058, #301 in `0e45843` | |
| 10 | An exclusion also covers a folder reached through a junction | DONE | ADR-0058 addendum, #306 in `40efd23`, installed as build 19 | |
| 11 | Every cleanup records what it deleted, and a deletion is checked afterwards | DONE | ADR-0047 and #259, #255; on build 17 since 20 Dec | |
| 12 | A vault restore works and leaves no orphans | DONE | #268, measured on build 17: up to 5 GiB and 20,000 files in under 1 s (`RELEASE-1.4.0-BUILD17.md`) | |
| 13 | No known way to lose data | OPEN | Three were found by 31 Dec 2026, in build 21 and before unless noted. A folder excluded by its plain path, without `/*`, did not protect what is in it (#342). A delete could leave its folder if another program swapped a subfolder for a link at that moment (#339, #341; for the weekly clean #327, already in build 21). All are merged (`3d8b698`) and in build 22, installed on 1 Jan 2027. Still open, found 31 Dec: an entry in `[safety] deny` with `[ ]` in the name, a relative path or `folder/*.*` protects less than it says, without a warning. Fixed in the release PR #344, merged by the owner on 1 Jan 2027 (`3cfaad9`); not in build 22, it reaches this PC with build 23. Before that: every build up to 18 had six, all where a junction or a later exclusion is involved (`RESUME.md`, checkpoint 36). All are fixed in #306, installed as build 19 on 28 Dec 2026 | No: build 23 |

## 3. It works on other people's PCs

| # | Must be true | State | Evidence, or what is missing | Owner needed |
|---|---|---|---|---|
| 14 | The current code is built, installed and passes rows 1 to 12 | DONE | Build 21 from `95e1da3` (the integration branch) is installed since 31 Dec and passed all twelve (`RELEASE-1.4.0-BUILD21.md`) | |
| 15 | Clean-profile install, first run and uninstall pass (row 13) | OPEN | Put off to the renamed beta build, by decision. Steps exist: `RELEASE-1.4.0-ROW13.md` | Yes: about 45 minutes |
| 16 | It was tried on a second PC with other hardware | OPEN | Never done. All measurements are from one PC with 32 GB and SSDs. A PC with 8 GB or a hard disk could behave differently: one candidate run peaked at 1,010 MB. **Known limit (27 Dec 2026): there is no second test PC.** The clean-profile install on this PC (row 15) is the only install test before the beta, so the first testers are the first other hardware | No |
| 17 | The weekly clean ends well inside its time limit | DONE | Build 22, first full run after the sign-in of 2 Jan 2027, 15:31 (run `585b2f3bd0f8`): 527.8 s of its 2,280 s limit, not stopped, nothing pending; 2,853,419,661 B removed, 0 paths in excluded folders, nothing reported removed that is still there (`RESUME.md`, 2 Jan 16:10). Build 17 took 2,437 s on 26 Dec with a large Temp leftover | |
| 18 | A growth snapshot on a busy PC is not lost | DONE | ADR-0046 addendum, #306 in `40efd23`, installed as build 19 | |
| 19 | The tray uses little memory and starts at sign-in | DONE | It starts at sign-in. Installed build 21, 31 Dec, 120 samples over two hours: its own memory 18.9 to 19.5 MB (limit 25, on its own memory since #317), 0.2 s of processor time in all, no more handles at the end than at the start | |
| 20 | The dashboard is usable in a narrow window | DONE | Below 657 px the header made the page wider than the window, and the first-run screen opened at its end. #330 (`f48d0d1`, 31 Dec) fixes both, measured down to 320 px | |
| 32 | The weekly clean really empties old Temp folders | OPEN | Found 30 Dec 2026: Windows' own cleaner leaves the folders of old test repositories, and the weekly clean then took each for a repository and kept it. One PC had 6,929, the oldest from 9 October. #327 fixes it: merged on 31 Dec (`3d8b698`), in build 22, installed on 1 Jan 2027. The weekly clean of 3 Jan is the first with it and will show it. An intact old repository in Temp still stays, on purpose. **2 Jan 2027, first run with it:** the Temp step removed nothing and kept 83 entries that hold a repository, a virtual environment or `node_modules` (26 Dec: 7,961). Nothing there was both older than 7 days and a leftover, so this run cannot show the fix working; the 1,768 leftovers younger than 7 days on 30 Dec reach that age from about 6 Jan | No |

## 4. What testers see and send

| # | Must be true | State | Evidence, or what is missing | Owner needed |
|---|---|---|---|---|
| 21 | A beta report the tester reads, saves and sends; nothing leaves by itself | DONE | ADR-0057, #300 in `0e45843`. No paths or file names | |
| 22 | The report can answer every gate | DONE | Weekly clean on, space freed and useful alerts are in it. Features used are in it since #331 (`231a7f6`). Forecast against actual needs no field: it is computed from the snapshots in the report (#332). #332 is merged (`3d8b698`) | No |
| 23 | Every feature is unlocked, with no license needed | DONE | `BETA_ALL_UNLOCKED`, ADR-0051. No module reads a license | |
| 24 | The forecast is shown only if it passes its own test | DONE | It does not pass on every kind of PC, so it is hidden (ADR-0056). The beta does not need it | |
| 25 | Whether the growth alert is on by default is decided | OPEN | Its four weeks end on 15 Jan 2027. It is off until then | Yes: decide on the numbers |
| 26 | Testers know which mode to use | OPEN | Decided 27 Dec 2026: testers start in safe mode, as every install does. A draft of the guide says so; it waits for the owner's approval | Yes: approve the text |
| 33 | A tester can exclude a folder without editing a file | OPEN | Found 31 Dec 2026 while writing the guide: the list is only in `config.toml`. The app has no page for it. It works, but it is the most important safety setting, and a typing mistake there stops the app from cleaning at all. **2 Jan 2027:** the page exists (Settings, Excluded folders; ADR-0059) on `integration/run-2027-01-02`, reviewed twice with planted faults; it waits for the release PR and then build 23 | Yes: merge the release PR |
| 27 | The license is clear | DONE | Apache-2.0, ADR-0049, #283 | |
| 28 | Installer, README and download page say it is unsigned, with the Windows steps | OPEN | README, HOWTO and the download page have it for the old name; all three need the new name and link. Decided 27 Dec 2026: the text says plainly that Windows will warn, and why. A draft of 31 Dec waits for the owner's approval | Yes: approve the text |
| 29 | A tester guide, a feedback form and a script that adds up the reports | OPEN | The script is merged (#332, `3d8b698`). The guide and the form are drafts for the owner's approval. The repository has bug and feature forms only | Yes: approve the text |
| 30 | Recruitment texts | OPEN | Not drafted, on purpose | Yes: approve each text, and post it |

## 5. Around the code

| # | Must be true | State | Evidence, or what is missing | Owner needed |
|---|---|---|---|---|
| 31 | Main is green, and every evaluation runs in CI or has a written reason why not | DONE | #303 in `288aa36`; a test refuses a new one that no list names | |

## Not needed for the beta

- Code signing, a payment provider and the Apple program: after the gates pass.
- The signing key for licenses and the `cryptography` dependency: before licensing is switched on.
- The forecast.
- **A scan that reuses the size of unchanged cache folders.** Parked on 30 Dec 2026, after the beta. The plan is written: Windows' own change journal says what changed, and whatever it cannot answer is measured in full. Measured with a prototype on one real profile, one run each: 721 s in full, 533 s with the unchanged folders reused (26% less).

## Order

1. Finish 17: the next full weekly clean is the measurement (3 January, or earlier after a Windows sign-in).
2. While the name is open: 22 and 29.
3. With the name: 3 and 5 side by side, then 28, 6, 7.
4. The renamed beta build: 14 again, then 15. 16 stays a known limit until the first testers.
5. 30, then the first ten testers.
