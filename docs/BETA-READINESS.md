# Beta readiness

What must be true before the first public beta under the new name. Written 27 Dec 2026 against main
`0e45843`. Update the row when its state changes; a row is DONE only with evidence next to it.

The plan behind it is `docs/specs/product-roadmap.md` (3a to 3c). Nothing is released, bought,
registered or posted from this list without the owner.

**Today: 9 done, 22 open.** Seven of the open ones need a decision or an action by the
owner; three more need the weekly release merged. The first blocker is the name.

## 1. Name and identity

| # | Must be true | State | Evidence, or what is missing | Owner needed |
|---|---|---|---|---|
| 1 | The final name is chosen after a knock-out search | OPEN | The last candidate's search ended with a trademark risk in the EU, so it is on hold. The list of names is private | Yes: choose |
| 2 | Domains are bought | OPEN | On purpose: only after the beta passes its gates. The beta can run on GitHub Pages | Yes: confirm the beta starts without one |
| 3 | A logo and look of its own: app, tray, favicon, header, social picture, landing page | OPEN | Waits for 1. Two or three directions first, then one is applied | Yes: pick one |
| 4 | The interface takes its name from one place | OPEN | `branding.PRODUCT_NAME` exists. 54 lines of Python still have the old name inside a string, and some of those are identifiers that belong to 5 | No |
| 5 | An installed copy moves to the new name with no lost data and nothing left behind | OPEN | Not started. Scheduled tasks, notification identity, link handler, uninstall entry, folders; restore must work for every earlier clean. Needs the third data-safety review and a proven way back | No |
| 6 | The GitHub repository has the new name | OPEN | Waits for 1 and 5. GitHub forwards old links | Yes: rename |
| 7 | The old public download no longer competes with the beta | OPEN | Version 1.3.0 (25 Jul 2026) is still "Latest" under the old name. Decided 27 Dec 2026: it stays, with an "outdated" note in its text. The note is not up yet | No |

## 2. Safety

| # | Must be true | State | Evidence, or what is missing | Owner needed |
|---|---|---|---|---|
| 8 | Nothing runs without the exclusion list | DONE | ADR-0054, #295 in `4412f6e` | |
| 9 | A scan does not look inside an excluded folder | DONE | ADR-0058, #301 in `0e45843` | |
| 10 | An exclusion also covers a folder reached through a junction | OPEN | Written, tested and reviewed; in the weekly release `release/2027-01-31` | Merge, in the weekly release |
| 11 | Every cleanup records what it deleted, and a deletion is checked afterwards | DONE | ADR-0047 and #259, #255; on build 17 since 20 Dec | |
| 12 | A vault restore works and leaves no orphans | DONE | #268, measured on build 17: up to 5 GiB and 20,000 files in under 1 s (`RELEASE-1.4.0-BUILD17.md`) | |
| 13 | No known way to lose data | OPEN | Main and every build so far have six, all where a junction or a later exclusion is involved (`RESUME.md`, checkpoint 36). All are fixed in the weekly release. DONE when that is merged and the build after it is installed | Merge, in the weekly release |

## 3. It works on other people's PCs

| # | Must be true | State | Evidence, or what is missing | Owner needed |
|---|---|---|---|---|
| 14 | The current code is built, installed and passes rows 1 to 12 | OPEN | Build 17 passed all twelve and is installed. Build 18 from `0e45843` is built and stays uninstalled: it has the same six gaps as build 17 (row 13). Build 19, with the weekly release in it, is the next one to install | No |
| 15 | Clean-profile install, first run and uninstall pass (row 13) | OPEN | Put off to the renamed beta build, by decision. Steps exist: `RELEASE-1.4.0-ROW13.md` | Yes: about 45 minutes |
| 16 | It was tried on a second PC with other hardware | OPEN | Never done. All measurements are from one PC with 32 GB and SSDs. A PC with 8 GB or a hard disk could behave differently: one candidate run peaked at 1,010 MB. **Known limit (27 Dec 2026): there is no second test PC.** The clean-profile install on this PC (row 15) is the only install test before the beta, so the first testers are the first other hardware | No |
| 17 | The weekly clean ends well inside its time limit | OPEN | Build 17 took 2,437 s of 2,700 s. #298 stops at 38 minutes and reads far less. The weekly task is off since 27 Dec 2026 until build 19 is installed (row 13); its first real run after that is the measurement | No |
| 18 | A growth snapshot on a busy PC is not lost | OPEN | Written, tested and reviewed; in the weekly release `release/2027-01-31` | Merge, in the weekly release |
| 19 | The tray uses little memory and starts at sign-in | OPEN | In the code (ADR-0052). To be measured on build 19 against its limit of 50 MB | No |
| 20 | The dashboard is usable in a narrow window | OPEN | Below about 500 px the page header is wider than the window | No |

## 4. What testers see and send

| # | Must be true | State | Evidence, or what is missing | Owner needed |
|---|---|---|---|---|
| 21 | A beta report the tester reads, saves and sends; nothing leaves by itself | DONE | ADR-0057, #300 in `0e45843`. No paths or file names | |
| 22 | The report can answer every gate | OPEN | Weekly clean on, space freed and useful alerts are in it. Missing: features used, forecast against actual | No |
| 23 | Every feature is unlocked, with no license needed | DONE | `BETA_ALL_UNLOCKED`, ADR-0051. No module reads a license | |
| 24 | The forecast is shown only if it passes its own test | DONE | It does not pass on every kind of PC, so it is hidden (ADR-0056). The beta does not need it | |
| 25 | Whether the growth alert is on by default is decided | OPEN | Its four weeks end on 15 Jan 2027. It is off until then | Yes: decide on the numbers |
| 26 | Testers know which mode to use | OPEN | Decided 27 Dec 2026: testers start in safe mode, as every install does. The guide still has to say what is off there and how to switch | No |
| 27 | The license is clear | DONE | Apache-2.0, ADR-0049, #283 | |
| 28 | Installer, README and download page say it is unsigned, with the Windows steps | OPEN | README, HOWTO and the download page have it for the old name; all three need the new name and link. Decided 27 Dec 2026: the text says plainly that Windows will warn, and why | No |
| 29 | A tester guide, a feedback form and a script that adds up the reports | OPEN | None exists. The repository has bug and feature forms only | No |
| 30 | Recruitment texts | OPEN | Not drafted, on purpose | Yes: approve each text, and post it |

## 5. Around the code

| # | Must be true | State | Evidence, or what is missing | Owner needed |
|---|---|---|---|---|
| 31 | Main is green, and every evaluation runs in CI or has a written reason why not | DONE | #303 in `288aa36`; a test refuses a new one that no list names | |

## Not needed for the beta

- Code signing, a payment provider and the Apple program: after the gates pass.
- The signing key for licenses and the `cryptography` dependency: before licensing is switched on.
- The forecast.

## Order

1. Merge 10, 13 and 18, build again, finish 14, 17, 19.
2. While the name is open: 20, 22, 29, and 4 as far as it does not touch identifiers.
3. With the name: 3 and 5 side by side, then 28, 6, 7.
4. The renamed beta build: 14 again, then 15. 16 stays a known limit until the first testers.
5. 30, then the first ten testers.
