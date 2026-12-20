<p>
  <img src="https://raw.githubusercontent.com/gaurav-gandhi-2411/reclaim/main/docs/assets/logo-lockup.png" alt="Reclaim" width="300" />
</p>

# Reclaim

Reclaim finds files on your Windows PC that are safe to remove — caches your tools rebuild
automatically, temp files, and duplicate copies — and shows you exactly why each one is safe
before anything happens. Nothing is deleted without you clicking, and by default what you review
and select goes to the Windows Recycle Bin, so it's recoverable the same way as if you'd deleted
it yourself. The one exception is the fixed list of caches other programs rebuild on their own
(the one-click clean and the optional weekly clean, below), which are removed with each tool's
own cleaning command and so have nothing to restore.

## Download

**[Download Reclaim for Windows -> latest release](https://github.com/gaurav-gandhi-2411/reclaim/releases/latest)**
&nbsp;—&nbsp; **Windows only (Windows 10 and 11; `packaging/RELEASE_RUNBOOK.md`, `c0ad89f`).**

Download `reclaim-setup.exe` from the page above and run it. No admin prompt, no account, no
sign-up, nothing installed beyond the app itself.

Windows will likely show a SmartScreen warning the first time you run it ("Windows protected your
PC") — this is expected for a small, unsigned, low-download-count app, not a virus verdict. Click
**More info** -> **Run anyway**. Full explanation, including the antivirus false-positive some
scanners raise on freshly-built binaries: see
["First run: SmartScreen and antivirus prompts"](#first-run-smartscreen-and-antivirus-prompts-expected-not-a-compromise-signal)
further down.

## First run

Reclaim starts in **Simple mode** — one button, no path typing, no decisions to make:

1. Run the installer — no admin prompt, installs into your own user folder.
2. Open **Reclaim** from the Start Menu.
3. Your browser opens automatically to the Reclaim dashboard.
4. A one-time screen explains safe mode before anything else is usable — read it, then continue.
5. Click **Clean My Computer**. This is one click and no scan first: it cleans only the fixed list
   of caches other programs rebuild by themselves (package-manager caches, temp files not touched
   for a week, old crash dumps, and the caches of browsers that are closed), then reports what was
   freed and what was skipped and why. Your own documents and downloads are never on that list.
6. Want more to review? Click **Scan my files for more to review**. It scans your own user folder
   (never a whole-drive traversal unless you separately choose **Scan the whole drive (advanced)**
   and confirm), with a live progress bar, and shows what it found in plain language and real
   measured sizes. Only categorically-safe clutter is ever offered in Simple mode.
7. Click **Clean now** on those results — one confirmation, then it's done.
8. What you clean from a scan is **moved to the Recycle Bin** — empty the Recycle Bin afterward to
   actually free up the disk space. The one-click clean above has nothing to restore (rebuildable
   caches).

Want more control — custom folders, duplicate detection, AI-powered suggestions, individual
review of every item before it's touched? Click **Switch to Advanced** in the header at any
time. Nothing in Simple mode is a one-way door; you can move between the two freely.

Right after a full scan of your profile, Reclaim quietly prepares duplicate detection in the
background at low priority so the dashboard is ready when you open it; a new scan or closing
Reclaim cancels it and already-computed work is kept (`[dedup] warm_after_scan`, default on;
[ADR-0040](docs/architecture/adr/0040-background-dedup-warmup.md)).

## New in 1.4.0

Full list and known limits: [CHANGELOG.md](CHANGELOG.md). Guide: [docs/HOWTO.md](docs/HOWTO.md).

- **Agent Leftovers** ([ADR-0043](docs/architecture/adr/0043-agent-artifacts-cleanup.md)): git worktrees,
  throwaway clones and scratch folders that AI coding agents leave behind, offered only when
  proven finished (everything pushed, nothing hidden, no program using it) and never deleted
  outright: each goes to the restorable vault. Off by default and always off in safe mode.
  `reclaim agent-artifacts` shows what would be offered without changing anything.
- **Move to Another Drive** ([ADR-0044](docs/architecture/adr/0044-relocate-behind-a-junction.md)): moves a big
  folder (a model cache, say) to another fixed drive and leaves a link at the old place, checking
  every file by SHA-256 and keeping the original until you separately confirm deleting it.
  Docker and WSL are shown with their own steps and never moved by Reclaim. Dashboard tab and
  `reclaim relocate`.
- **Use Reclaim from your AI assistant**: Claude Desktop, Claude Code or Codex CLI can ask for a
  plan to free space and read the disk status over a local MCP server. The assistant cannot name
  a file, and every clean needs your click on an approval card in Reclaim's own window.
- **Fail-closed exclusions**: if Reclaim cannot fully read a folder, it protects it instead of
  assuming nothing in it is excluded (#190).

## Safe mode

Safe mode is on for every fresh install, and it isn't just a default that could quietly slip —
it's a structural guarantee (see [ADR-0023](docs/architecture/adr/0023-stage2-safe-mode-safety-boundary.md)
for the full technical proof):

- **Everything you select in a review goes to the Recycle Bin.** Never a permanent delete, no
  matter what you select. (The fixed list of rebuildable caches cleaned by the one click and the
  weekly clean is the exception: those use each tool's own cleaning command.)
- **Nothing applies automatically.** You always pick what to clean and confirm it — Reclaim never
  acts on its own (the one opt-in exception is the [weekly cache clean](#weekly-cache-clean-optional-off-by-default),
  which you must switch on and which only touches regenerable caches).
- **The riskiest categories stay off** (exact-duplicate detection, ML model caches, and
  dev-environment folders) until you explicitly opt in to power mode.
- **Power mode is a typed opt-in, and reversible.** It unlocks the full toolset (permanent delete
  for rebuildable caches, auto-apply) only after you type an exact confirmation phrase in the
  dashboard. You can switch back to safe mode at any time, with no confirmation required.

## Weekly cache clean (optional, off by default)

**Settings -> Weekly cache clean** lets Reclaim clear only what other programs rebuild on their
own, once a week (Sundays, 10:00; `src/reclaim/autoclean_schedule.py`, `2b08812`), with no clicks
from you. It is the one thing in Reclaim that
runs without you picking each item, so it is **off until you turn it on**, and it is deliberately
tiny (see ADR-0034):

- **Only a fixed list:** package-manager download caches (cleaned with each tool's own command),
  temp files untouched for 7+ days (`DEFAULT_MIN_AGE_SECONDS` in `src/reclaim/regenerable.py`,
  `6f1379e`), old crash dumps, and caches of browsers that are *not
  running*. Never your documents, downloads, the Recycle Bin, or the quarantine vault.
- **Skips anything in use,** and tells you how many files it left alone. If a package-manager
  cache (such as uv's) was busy, it also retries shortly after you next sign in; a sign-in
  with nothing left to retry does nothing and shows no notification.
- **Shows a notification** ("Freed X, C: now Y% used") only when something was freed or skipped.
- **Per Windows account:** the task is named `Reclaim Weekly Auto-Clean (<your username>)`, runs
  without administrator rights, and only while you are signed in. Turning the toggle off removes
  it, and a leftover task does nothing once the setting is off.
- **Upgrades keep it current:** installing a new version re-registers the task (only if the toggle is on), so you never have to switch it off and on again.
- **Needs the installed app** (a source checkout has no `reclaim.exe` to schedule; the toggle
  explains this instead of failing silently).

By hand: `reclaim auto-clean` previews (a dry run); `reclaim auto-clean --apply` really cleans.
Every item is recorded in `data/regenerable_audit.jsonl`. A run that really deleted also writes
`data/deletion_manifests/<run id>.jsonl`: one line per removed path (path, size, modified time,
rule), capped per run and rotated (newest 100 runs, 256 MiB). A path that was still on disk after
the delete is never listed as removed: it gets a `"kind": "failed"` line with the reason, and the
footer counts `entries_failed`. Package-manager tools delete their
own files, so they get one line each (command, cache size before and after) and are not listed
file by file. A dry run writes no manifest.
With `--json`, every path of a run that starts executing the command prints exactly one JSON
document on stdout (human text goes to stderr): the run report, or
`{"status": "skipped" | "error", "reason": ..., "applied": false}` when nothing ran. `reason` is
one of `autoclean_disabled`, `nothing_to_do`, `busy`, `config_invalid`, `elevated`, `run_failed`;
errors caused by an exception add `error_type` (the exception class name only -- the full text is
on stderr). `auto-clean --reconcile-task --json` (the installer hook) follows the same contract and
adds one status and one reason for its success path: `{"status": "ok", "reason":
"task_registered", "applied": false}` (setting off: `skipped`/`autoclean_disabled`; source run:
`skipped`/`nothing_to_do`; schtasks failure: `error`/`run_failed`). argparse usage errors and `--help` are printed by argparse and are not JSON, and
Ctrl+C / `SystemExit` are deliberately not caught.

**Pytest temp folders (a separate opt-in, config file only).** Old `pytest-<N>` folders in
`%TEMP%\pytest-of-<you>` (newest file over 7 days old, nothing open; `PYTEST_TEMP_MIN_AGE_SECONDS` in `src/reclaim/regenerable.py`, `67925c6`) are *not* in the list above
and are never touched unless you set `[regenerable] pytest_temp = true` in `config.toml` (there is
no Settings toggle for it). Pytest temp folders are shared by every project you test, and Reclaim
cannot tell which project made a given folder: turn it on only if none of them is a project you
are protecting (your `[exclusions]` names cannot reliably protect them; a `[safety] deny` path
pattern can). `reclaim auto-clean --include-pytest-temp` previews it without turning it on.

## How to restore something

**Primary path: Windows' own Recycle Bin.** In safe mode (the default for every install),
everything Reclaim removes goes to the Recycle Bin — restoring it is exactly like recovering
anything else you deleted yourself: open the **Recycle Bin**, find the file, right-click ->
**Restore**.

The dashboard's **Quarantine & Restore** tab restores a different thing: Reclaim's own internal
vault, which is only used in power mode. It cannot restore Recycle-Bin batches (safe mode's
default method) by design — Windows already owns that recovery path, and Reclaim doesn't
duplicate it. If you're on safe mode (the default), the Recycle Bin above is the path you want.

## Uninstalling

Uninstalling Reclaim from Windows' "Add or remove programs" leaves your `data` folder (scan
history, the quarantine vault, logs) in place by default, and asks whether you also want to
delete it — because that folder can still hold files parked in Reclaim's vault from power mode
that you haven't restored yet. Choose **No** (the default) if you're at all unsure; choose
**Yes** to remove everything Reclaim ever wrote to disk. Running the uninstaller silently
(`/VERYSILENT`) always preserves your data, regardless of that prompt.

## Screenshots

<p>
  <img src="https://raw.githubusercontent.com/gaurav-gandhi-2411/reclaim/main/docs/assets/screenshots/01-first-run.png" alt="First-run screen explaining Simple mode and safe mode before anything else is usable" width="800" />
</p>

**First run** — Simple mode and safe mode explained before you can do anything else, including
what's restricted and a link to the license.

<p>
  <img src="https://raw.githubusercontent.com/gaurav-gandhi-2411/reclaim/main/docs/assets/screenshots/02-simple-idle.png" alt="Simple mode idle screen with a single Clean My Computer button" width="800" />
</p>

**Simple mode** — one button. No path typing, no categories to configure, no decisions before
you've seen anything.

<p>
  <img src="https://raw.githubusercontent.com/gaurav-gandhi-2411/reclaim/main/docs/assets/screenshots/03-simple-scanning.png" alt="Simple mode live progress bar with a plain-language time estimate while scanning every fixed drive" width="800" />
</p>

**Live progress, never a silent wait** — an animated progress bar and a plain-language time
estimate while every fixed drive is scanned.

<p>
  <img src="https://raw.githubusercontent.com/gaurav-gandhi-2411/reclaim/main/docs/assets/screenshots/04-simple-results.png" alt="Simple mode results screen showing plain-language categories with real measured sizes and a Clean now button" width="800" />
</p>

**Plain-language results** — real measured sizes and *why* each category is safe (never an
invented confidence score), scoped to categorically-safe clutter only.

<p>
  <img src="https://raw.githubusercontent.com/gaurav-gandhi-2411/reclaim/main/docs/assets/screenshots/05-quickclean-success.png" alt="Quick Clean success message stating files were moved to the Recycle Bin, not freed" width="800" />
</p>

**Moved vs. freed, never conflated** — a real clean reports what actually happened: moved to
the Recycle Bin, with an explicit reminder that emptying it is a separate, manual step.

<details>
<summary>More screenshots (Advanced mode: Overview, Review Queue, AI Suggestions, Storage Treemap, Quarantine & Restore, light theme)</summary>

<p>
  <img src="https://raw.githubusercontent.com/gaurav-gandhi-2411/reclaim/main/docs/assets/screenshots/06-overview-advanced.png" alt="Advanced mode Overview tab with Quick Clean and full category breakdown" width="800" />
</p>

<p>
  <img src="https://raw.githubusercontent.com/gaurav-gandhi-2411/reclaim/main/docs/assets/screenshots/07-review-queue.png" alt="Review Queue showing individual candidates with keep vs. delete rationale" width="800" />
</p>

<p>
  <img src="https://raw.githubusercontent.com/gaurav-gandhi-2411/reclaim/main/docs/assets/screenshots/08-storage-treemap.png" alt="Storage treemap view" width="800" />
</p>

<p>
  <img src="https://raw.githubusercontent.com/gaurav-gandhi-2411/reclaim/main/docs/assets/screenshots/09-quarantine-restore.png" alt="Quarantine and Restore tab pointing to the Windows Recycle Bin for safe-mode batches" width="800" />
</p>

<p>
  <img src="https://raw.githubusercontent.com/gaurav-gandhi-2411/reclaim/main/docs/assets/screenshots/10-ai-suggestions.png" alt="AI Suggestions tab explaining that AI features are not included in the installer and are recommend-only when available" width="800" />
</p>

**AI stays recommend-only, and honest about what's installed** — this screenshot is from v1.3.0,
whose installer did not bundle the AI layer, so the tab said so instead of showing a broken or
empty tab. Since the bundled-ONNX change ([ADR-0030](docs/architecture/adr/0030-onnx-conversion-and-bundled-ai-installer.md))
the installer ships the models (see "Distribution status"), and the screenshot has not been
retaken. Either way, every suggestion goes through the exact same apply/safety check as
everything else in Reclaim — recommend-only, never auto-applied.

<p>
  <img src="https://raw.githubusercontent.com/gaurav-gandhi-2411/reclaim/main/docs/assets/screenshots/11-light-theme.png" alt="Overview tab in light theme" width="800" />
</p>

</details>

Crash-recovery and live-apply-progress screenshots (introduced in v1.2.0) have not been retaken
since — see the v1.2.0 screenshots in git history for those two states. Screenshots for the 1.4.0
pages (Move to Another Drive, Use Reclaim from your AI assistant) are under
`reports/screenshots/relocate/` and `reports/screenshots/assistant-setup/`.

## Questions, bugs, and privacy

- **Something go wrong, or found a bug?** See [SUPPORT.md](SUPPORT.md) for how to report it and
  what to include.
- **Want to know exactly what Reclaim does and doesn't send anywhere?** See
  [PRIVACY.md](PRIVACY.md) — short version: nothing leaves your machine.
- **Want to contribute code?** See [CONTRIBUTING.md](CONTRIBUTING.md).

---

# For developers

Rules-first Windows disk-cleanup tool. Deterministic detection for provably-safe categories, a
hard safety gate that runs before any candidate is generated, and fully recoverable actions
(vault + manifest, dry-run by default). The optional AI suggestions are recommend-only — see
`docs/CASE_STUDY.md` for what's actually wired in vs. specced for later. Full design: `reclaim-spec.md`. Build history: `PLAN.md`.

**Status:** Stage 2 shipped a double-click Windows installer with safe mode on by default —
see "Distribution status" below for the full picture, including what safe mode restricts and
why the installer is unsigned.

## Install from source

Requires Windows (the scanner and executor are NTFS-specific by design — junction/reparse-point
handling, `\\?\` long-path moves, Recycle Bin integration). For the double-click installer, use
the [Download](#download) section above instead — this is for development or the optional AI
layer, which the installer doesn't ship (see "Distribution status" below for why).

```powershell
uv tool install .
# or, if you use pipx instead of uv:
pipx install .
# for the applied-AI layer too (near-dup detection, semantic grouping, the clutter ranker):
uv tool install ".[ai]"
```

This installs one `reclaim` executable on your PATH. Verify it:

```powershell
reclaim --help
```

## CLI quick start

```powershell
# 1. Scan a directory (read-only — builds a local SQLite inventory index, touches nothing else).
reclaim scan "C:\Users\you\Downloads"

# 2. Launch the dashboard — opens your browser to the review UI automatically.
reclaim dashboard
```

The dashboard binds to `127.0.0.1` only (hard-enforced — see "Security" below) and shows, per
category: exact measured size, a plain-language rationale, and (where relevant) a rebuild
instruction. Everything defaults to dry-run: nothing on disk is touched until you explicitly
preview an apply and then confirm it a second time.

Prefer the CLI over the dashboard for a batch run:

```powershell
# Dry-run report only — never touches disk.
reclaim apply "C:\Users\you\Downloads"

# Real apply, Tier A (auto-quarantine-eligible) candidates only.
reclaim apply "C:\Users\you\Downloads" --apply --tier A
```

## Restoring a batch (CLI / power-mode detail)

Every `apply` prints a `batch_id`. Most categories vault into `data/quarantine/` with a 30-day (ADR-0001, `bead7a0`)
(or category-specific) retention window before permanent deletion; a few deterministically
rebuildable categories (package caches, dev artifacts, browser/temp caches, crash dumps) delete
immediately since their real recovery path was always "rebuild it," not "restore it" — see
ADR-0001 for the full rationale and `reclaim apply --help`/the dashboard's per-item recovery note
for which is which before you apply. An unusually large member of one of these rebuildable
categories may briefly show `method=vault` in a per-item report instead of `direct_delete` — a
cost-budget guard (ADR-0003/ADR-0032) routes it through the vault and then purges it back out
within the same `apply` call, rather than skipping its identity re-verification. The end result
is identical from your perspective (bytes gone by the time `apply` returns, real, measured
disk-free delta), just via a different internal mechanism for that one item.

```powershell
# From the CLI:
reclaim undo <batch_id>

# Or from the dashboard's Quarantine & Restore tab — same manifest, same guarantee, but only for
# vault-quarantined batches (power mode's default method). Under safe mode's default
# recycle_bin method, restore is Windows' own Recycle Bin — see "How to restore something" above.
```

Restore refuses to write outside the file's original location or a manifest entry whose vault
path doesn't resolve inside the configured vault directory (defense against a corrupted or
hand-edited `manifest.jsonl` — see the security notes below). A batch that mixes vaulted and
permanently-deleted items restores what's restorable and reports the rest as
`restore_unsupported`, never silently.

## Security posture

Reclaim moves and deletes files on your machine, so this is treated as a hard security boundary,
not an afterthought:

- **Loopback-only.** The dashboard server can only bind to `127.0.0.1`/`::1` — enforced at the
  argument-parsing layer, not just a default (`--host 0.0.0.0` is a hard parse error).
- **CSRF + DNS-rebinding defense.** Every mutating API call requires a per-process token the
  dashboard page itself carries (unreadable by a cross-origin page), and every API request's
  `Host`/`Origin` headers are checked against the exact loopback address the server is bound to.
- **No elevation.** Every mutating command refuses to run if the process holds an elevated
  (Administrator) token — an ordinary user's own filesystem permissions are part of what keeps
  this tool off protected system paths, and running elevated would silently remove that backstop.
- **Restore path-traversal guard.** `reclaim undo`/the dashboard's restore never writes to a
  protected system root and never trusts a manifest entry's vault path without first confirming
  it resolves inside the configured vault directory.
- **XSS-hardened dashboard.** File/directory names are attacker-controllable input (this tool's
  whole job is walking a real disk) — every render path treats them as text, never markup; see
  `tests/frontend/xss.test.mjs` for the regression test and `docs/CASE_STUDY.md` for the finding
  this closed.
- **`pip-audit` in CI**, failing the build on any known dependency vulnerability.

None of this is a substitute for reading what a category actually proposes before you apply it —
`SafetyValidator`'s deny-list is a floor, not a guarantee that every possible file you'd regret
losing is covered.

## Distribution status

**Stage 2** (ADR-0023, ADR-0024) turned this from "a CLI tool you clone and run yourself" into a
double-click Windows installer aimed at people who won't read the source first:

- **Safe mode is the default for every fresh install.** Recommend/review-only, Recycle-Bin-only
  deletes, and the highest-risk categories (`duplicates`/`model_caches`/`dev_artifacts`) forced
  off — structurally enforced (`evals/test_safe_mode_gate.py`), not a convention. Full behavior
  ("power mode") requires an explicit, typed, logged confirmation
  (`reclaim mode power --confirm "I understand this can permanently delete files"`) — see
  ADR-0023.
- **A double-click installer** (`packaging/reclaim.iss`, built with Nuitka `--standalone` +
  Inno Setup — see ADR-0024 for why this pair over Briefcase/MSI) installs per-user, no admin
  prompt (matches `reclaim.elevation.assert_not_elevated`'s "never runs elevated" invariant end
  to end), and adds a Start Menu / optional desktop shortcut that launches
  `reclaim.exe dashboard`.
- **Prebuilt releases are published** on [GitHub Releases](https://github.com/gaurav-gandhi-2411/reclaim/releases/latest)
  (`reclaim-setup.exe`, starting at v1.0.0) — that's the artifact the Download section at the
  top of this README links to. The build-it-yourself instructions below remain useful for
  verifying the binary yourself from source, or for building a fresh copy.
- **AI layer bundled, zero user steps** (Wave 1 P0-B, [ADR-0030](docs/architecture/adr/0030-onnx-conversion-and-bundled-ai-installer.md) — supersedes ADR-0024's
  original core-only decision). CLIP and MiniLM ship as pre-converted, pinned, SHA256-verified
  ONNX files (CLIP fp16, 175.8MB; MiniLM int8, 23.6MB — **199.4MB total**; `reports/ai/onnx_quality_parity/payload_sizes.json`, `8ca59fb`; the CLIP file is
  175,784,030 bytes, and the runbook's 167.6 is the same file in MiB (175,784,030 / 1,048,576); vs. the old
  torch-based `[ai]` extra's ~1,028MB delta, same file) bundled directly into the installer — no separate
  `pip install reclaim[ai]` step, no terminal, no Python knowledge required. Quality-parity
  measurement against the original torch models (on this project's own real gold eval sets, not
  a proxy): `reports/ai/onnx_quality_parity/`. Models load lazily (first AI-analysis click, never
  at app startup) and degrade gracefully — if a bundled model file is ever missing or corrupted,
  that specific AI track is skipped with a clear reason, the rest of the app (including every
  other AI track) keeps working.
### First run: SmartScreen and antivirus prompts (expected, not a compromise signal)

**This installer and `reclaim.exe` are unsigned.** Stage 2 Part C assessed code-signing options
(Azure Trusted Signing, ~$9.99/month, ADR-0031 `8ca59fb`, vs. staying unsigned) and the project shipped unsigned —
there's no revenue or user base yet to justify a recurring cost, and nothing about staying
unsigned today blocks signing later (see "Staying signing-agnostic" below). Two prompts are
expected as a direct consequence, and neither means the binary is unsafe:

- **Windows SmartScreen**, on first launch of `reclaim-setup.exe` (and/or `reclaim.exe`
  directly): *"Windows protected your PC" -> "Microsoft Defender SmartScreen prevented an
  unrecognized app from starting."* Click **More info**, then **Run anyway**. This is not a
  virus scan verdict — it's SmartScreen's reputation check, which any freshly-built or
  low-download-count binary fails regardless of actual safety, signed or not.
- **Antivirus false positives.** Some AV engines flag freshly-compiled, unsigned Nuitka/
  PyInstaller-style binaries heuristically (packed-executable + no publisher signature is a
  common malware shape, even though this build is neither packed nor obfuscated) — this project
  has already hit one AV/quarantine false-positive on a freshly-built binary during earlier
  testing. If your AV quarantines `reclaim.exe` or `reclaim-setup.exe`: restore it from
  quarantine, then add an exclusion for the install folder (Windows Security ->
  Virus & threat protection -> Manage settings -> Add or remove exclusions -> Folder). Only do
  this for a binary you built yourself from this source or downloaded from this repository —
  never for a binary from an untrusted source.

**Staying signing-agnostic.** The packaging pipeline (`packaging/reclaim.iss`) has no
`SignTool`/`SignedUninstaller` directive today — it builds and runs unsigned as-is. Adding
signing later needs no rework: a `signtool.exe` step on `entry_point.dist/reclaim.exe` before
Inno Setup packages it, plus a `SignTool=` line in `reclaim.iss` to also sign
`reclaim-setup.exe` itself. Neither `entry_point.py`, the build command, nor any safety-relevant
code changes either way.

Build it yourself:

```powershell
uv run python packaging/build_brand_assets.py   # regenerates packaging/reclaim.ico + wizard bitmaps

# Requires Git LFS (git lfs pull) so the bundled clip_vision_fp16.onnx (175,784,030 bytes per
# reports/ai/onnx_quality_parity/payload_sizes.json, over GitHub's plain-git per-file limit) is a
# real file, not a pointer stub — see
# packaging/RELEASE_RUNBOOK.md's preconditions (free RAM, disk space, closing other heavy
# sessions) before running a real release build.
pwsh packaging/build_installer.ps1
# -> packaging\dist\reclaim-setup.exe
```

`build_installer.ps1` runs the whole pipeline unattended and reproducibly: provisions a clean,
dev-toolchain-free build venv (`uv sync --extra ai --no-dev`, with a hard assertion that
`mypy`/`pytest`/`ruff` are genuinely unimportable before Nuitka starts — a contaminated venv
previously caused an out-of-memory Nuitka failure trying to compile mypy's own internals),
compiles with Nuitka `--standalone` (every AI-layer package needs an explicit
`--include-package` — Nuitka's static analysis doesn't follow this codebase's lazy
`importlib.import_module()` calls), monitors the compile for machine-contention stalls (aborts
within minutes rather than hanging for hours if compiler output stops while system CPU isn't
actually busy — a real incident on a shared dev machine, see PLAN.md's Wave 1 P0-B checkpoint),
then packages with Inno Setup and reports the final installer size. Full preconditions and
expected numbers: `packaging/RELEASE_RUNBOOK.md`.

(`--windows-console-mode=attach`, baked into the script: the Start Menu/desktop shortcut
launches `reclaim.exe dashboard` with no console around it, so `attach` means no console window
pops up for that path; `reclaim.exe scan ...` run from an existing terminal still gets its
stdout in that terminal — `disable` would silently drop it, `attach` uses whatever console
already exists and creates none otherwise.)

`packaging/test_packaged_safe_mode.ps1` is the safety proof that runs against the **actual
compiled artifact** (not the dev tree): fresh-install defaults to safe mode, a real `--apply`
batch against a config.toml that tries to re-enable the force-off categories still resolves to
`method=recycle_bin` (never vault/direct_delete), and typed confirmation is the only door to
power mode — all verified against both the raw Nuitka `--standalone` build and a real
Inno-Setup-installed copy (silent install → run → silent uninstall, no admin prompt at any
step).

## Development

```powershell
uv sync --all-groups
uv run pytest              # unit tests
uv run pytest evals/ -v    # SafetyValidator hard gate + perf smoke tests (slower — real git ops)
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

Frontend regression tests (jsdom, no browser download required):

```powershell
cd tests/frontend
npm ci
npm test
```

See `PLAN.md` for the full build history (including the real-disk validation runs and the bugs
they found), `docs/architecture/adr/` for every architectural decision, and `docs/CASE_STUDY.md`
for the narrative writeup.

## License

Licensed under the [Apache License, Version 2.0](LICENSE). [`NOTICE`](NOTICE) carries the
copyright line and the data-deletion notice: read it before use, because this software can
permanently delete files. Third-party packages and model weights, and their licenses, are listed
in [`NOTICES.md`](NOTICES.md). The license grants no rights to the project's name or marks
(Apache-2.0 §6). Paid Pro and Team features, when they exist, will live outside this repository
under their own terms; everything in this repository stays Apache-2.0 (ADR-0049).
