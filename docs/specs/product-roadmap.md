# Product Roadmap Spec — from Reclaim to a paid developer tool

**Owner:** GG. **Executor:** Claude Code orchestrator with executor + verifier subagents (`C:\Users\gaura\.claude\agents\`).
**Status:** decisions taken 20 Dec 2026 (§1). This spec governs product work after the current build 17 / draft 1.4.0 round.
**Unchanged:** CLAUDE.md safety rules, the merge gate, the hard exclusions, the stricter merge bar and reporting rules from `docs/specs/autonomous-run-2026-10.md` (§2, §3, §6, §7, §8).

---

## 1. Decisions (GG, 20 Dec 2026)

| # | Decision |
|---|---|
| D1 | **Positioning:** a disk tool for builders first (developers, ML engineers, heavy AI-agent users); IT organizations second, after individual retention is proven. Not a general consumer cleaner. |
| D2 | **Business:** paid niche tool now, real business later. Cross-platform, Mac first after Windows; team/IT angle after that. |
| D3 | **Sequencing: validate first.** Windows ambient features + a 4-week beta with 10–20 developers. Mac = design spike only until the beta passes its gates (§6). |
| D4 | **Rename now.** "Reclaim" collides with Reclaim.ai. The first public release ships under the new name. 1.4.0 stays a draft, never published as "Reclaim". |
| D5 | **Open core.** Free core stays open source; Pro and Team features are closed and paid. |
| D6 | **Paid essentials** (Windows code signing, Apple Developer Program, payment provider) are approved **only after the beta passes its gates.** Until then: no paid service of any kind. The beta ships unsigned, and the docs say so plainly. |

---

## 2. Phase 0 — finish the current round (in progress)

Build 17, install, draft 1.4.0 release. **Change:** do not publish it, and don't put the name "Reclaim" into anything new that would be public (domain, store listing, package registry). Keep the draft for its release notes and measurements.

---

## 3. Phase 1 — rename and identity

### 1a. Name research (CC), then GG picks

- Shortlist **8–10** names. Criteria: short, pronounceable, suggests space/clarity/safety, not generic, works on Windows and Mac.
- For each, check and record evidence (free checks only, no purchases): `.com` / `.dev` / `.app` domain availability (WHOIS), GitHub org and repo name, PyPI, npm, winget and Homebrew package names, Microsoft Store and Mac App Store search, a USPTO and WIPO trademark search in software classes (record the search URL and results), and an obvious-conflicts web search.
- Output: a table with every check and a recommended top 3, with reasons. **GG picks.** Nothing is registered or bought (domains included) until GG approves.

### 1b. Identity (after GG picks)

Distinct logo and visual identity first, then applied everywhere: app icon (Windows .ico all sizes; Mac .icns later), tray icon (light/dark, 16–32 px), favicon, dashboard header, social/OG preview image, landing page on GitHub Pages (free). Never reuse another project's logo. Screenshots of every surface in light and dark.

### 1c. Rename migration (safety-critical — stricter bar + third data-safety pass)

An installed user must upgrade from Reclaim to the new name with **zero data loss and zero orphans**:
- Install dir, data dir, index, vault, deletion manifests, logs, config (incl. exclusions, `index_dir`): migrated or referenced. **Vault restore must still work for every pre-rename batch** — test it end to end.
- Scheduled tasks (all three), notification identity (AUMID), protocol handler, uninstall registry entry: old ones removed only after the new ones are proven registered; uninstaller handles both.
- Upgrade-in-place test from build 17 on GG's machine, with rollback to build 17 proven.
- Repo rename on GitHub (redirects keep old links working); README and docs updated; CHANGELOG notes the rename.

---

## 4. Phase 2 — ambient features (Windows)

Goal: the user never thinks about disk space. The app works in the background and speaks up only with something specific.

### 2a. Tray app
- Always-on tray icon showing C: state (e.g. color by % used) and a tooltip with free space plus the forecast.
- Menu: one-click clean, open dashboard, last weekly-clean result, pause auto-clean, quit.
- Budget: **< 25 MB of private memory and ~0% CPU idle**, measured (restated from "< 50 MB RAM" on 29 Dec 2026, ADR-0052 decision 9). It never runs a scan itself; it reads state the scheduled tasks produce.
- Starts at logon (per-user, no admin); the uninstaller removes it.

### 2b. Days-to-full forecast
- From growth snapshots (exists since #244/#253), per volume: "C: reaches 90% in ~N days at the current rate", **with an interval**, or "growth unclear" when the data doesn't support a forecast. Never a fake-precise number.
- Robust to step changes (a 20 GB model download is an event, not a trend): use robust trend estimation over recent daily deltas, and treat detected steps separately.
- **Eval (hard requirement before the forecast is shown by default):**
  - Data: GG's real snapshots (since 18 Dec), beta users' exported snapshots (§5), and synthetic series with known ground truth (steady growth, bursts, cleanups, flat).
  - Rolling-origin backtest. Metrics: absolute error in days-to-threshold, **prediction-interval coverage** (nominal 80% → measured), and alert lead time.
  - Baselines: naive last-7-day linear trend and last-week delta. The forecast ships only if it beats both on error *and* has honest coverage (within ±10 points of nominal).
  - Report per-series results, not just averages.

### 2c. Cause-named alerts
- Extend the 80% alert and the growth alert: "C: grew 18 GB in 3 days, mostly `<folder>` (agent scratch for `<project>`)", with a button to the relevant review screen.
- Uses existing growth attribution; exclusions apply (excluded projects appear only as one aggregate line).
- The growth alert stays opt-in until its 4-week evaluation (clock 18 Dec 2026 → 15 Jan 2027) passes. Then decide default-on with measured precision and false-alarm rate.

### 2d. Weekly digest
- After each weekly auto-clean: a toast plus a dashboard page with what was cleaned (bytes per category, from the deletion manifest), what was skipped and why, growth this week with its top causes, the forecast, and suggested review actions with sizes.
- Local only. No email, no server.

### 2e. Open-core boundary + offline licensing scaffold
- Decide and document which features are **Core (OSS)** vs **Pro** vs **Team**. Proposed: Core = scan, safe one-click, weekly auto-clean, deletion manifest, vault/restore, 80% alert. Pro = relocate, growth attribution + forecast + cause alerts, weekly digest, AI-assistant (MCP) control, agent-leftovers cleanup. Team = policy + reporting (§7).
- Pro/Team code lives outside the public repo (a private repo or package), and the public core must build and run without it.
- Offline license keys (signed, verified locally, e.g. Ed25519), no server. **Disabled during the beta: all features unlocked.**
- Check the current repo license and confirm all contributions are GG's, so relicensing the core is possible. Recommend the core license (permissive, e.g. Apache-2.0 or MIT) with reasoning.

---

## 5. Phase 3 — beta and validation

### 3a. Beta release
- First public release under the new name, **unsigned** (D6). The README and download page state that plainly, with the SmartScreen steps.
- Beta mode: all features on; an in-app **"Export beta report"** button writes a local, anonymized JSON file the user can send voluntarily (no telemetry, no server).
- The report contains: weeks active, whether auto-clean is still enabled, GB recovered per week, alerts shown and the user's "useful / not useful" marks, forecast-vs-actual pairs, features used, errors. **No paths or file names.** Show the user the exact contents before saving.

### 3b. Validation (GG recruits — CC prepares)
- CC prepares: a recruitment post per channel (Reddit dev subs, Hacker News "Show HN", relevant Discords, LinkedIn), a short tester guide, a feedback form (GitHub issue template), and an aggregation script for the beta reports.
- **GG approves every post's final text before anything goes out** and posts it himself. CC posts nothing.

### 3c. Gates (go/no-go for paid essentials and the Mac port)
Proposed thresholds, measured at week 4 over ≥10 active testers:
1. **Retention:** ≥ 40% still have weekly auto-clean enabled.
2. **Value:** median recovered ≥ 5 GB per user per month.
3. **Alert quality:** ≥ 70% of alerts marked useful.
4. **Willingness to pay:** ≥ 3 testers say they would pay, with a price they name.
5. **Safety:** zero reported data-loss incidents.

Pass → approve the paid essentials (D6) and start the Mac port. Fail → report why, and recommend iterate / reposition / stop. No moving the gates after seeing the data.

---

## 6. Phase 4 — Mac design spike (design only until the gates pass)

- Architecture: split into a portable core (rules, index, vault, attribution, forecast) and a platform layer. List every Windows-specific dependency and its Mac equivalent.
- Mac-specific risks to resolve on paper and in small prototypes:
  - **APFS clones** share blocks the way hardlinks do: the same overclaim risk. How to detect shared extents, and what the reclaimable estimate does when it can't.
  - **Purgeable space and local Time Machine snapshots:** what "free space" means, and how attribution and the forecast treat it.
  - Full Disk Access (TCC) permission flow; launchd agents; menu-bar app; notifications; notarization (needs the Apple Developer Program — only after the gates).
  - Mac-specific caches: Xcode DerivedData, simulators, Homebrew, CocoaPods, `~/Library/Caches`, Docker Desktop's VM disk.
- Prototype on **GitHub Actions macOS runners** (free for public repos) for the portable core's tests. Note in the spike what can't be tested without a real Mac.
- Output: `docs/specs/mac-port.md` with effort estimate and risk list.

---

## 7. Phase 5 — Team / IT (design only)

- Pitch: engineering laptops fill with models, Docker, venvs and agent worktrees; generic IT cleanup tools don't understand developer caches safely.
- v1 without a server: a **policy file** (categories, schedules, thresholds, exclusions) deployable via Intune / Jamf / GPO, and **local reports** exported as JSON/CSV that IT collects with existing tools.
- Later (only with paying customers): a central dashboard. Note hosting, security and compliance implications (SOC 2 expectations, data minimization — no paths leave the machine by default).
- Output: `docs/specs/team-it.md`.

---

## 8. Non-goals (now)

General consumer cleaning features (registry cleaning, "speed up your PC"), anything resembling scareware, Linux, mobile, a hosted backend, paid ads.

---

## 9. Reporting

Every phase: full per-item reports (what was done, evidence, numbers, what changed, what remains), VERIFIED vs BELIEVED, disk footprint at session end. Decisions that need GG go on WHEN GG HAS TIME with exact steps; CC never waits idle on them.
