# 0034. Regenerable tier: a closed allow-list that frees real space in safe mode

## Context

On 2026-10-01 the owner's default-mode "Clean My Computer" yielded **0 auto-cleanable
candidates** — the original "a fresh install cleans nothing" P0 in a new form. The cause is the
interaction of two correct decisions in ADR-0023 (safe mode):

1. every scan-driven candidate is forced to Tier B (review-only, guarantee 3), and
2. every apply in safe mode is Recycle-Bin-only (guarantee 1).

A Recycle Bin move frees **no disk space** until the bin is emptied (the #48 house rule), so even
a fully-reviewed safe-mode apply of the categories that matter most — package caches, aged TEMP,
crash dumps, browser caches — reclaims nothing. Measured on the owner's drive on 2026-10-01:
`C:` was 96% used, with `uv`'s cache alone at 26.7 GB and npm's at 2.2 GB; the product could
neither show those as "safe" nor free them.

ADR-0023's guarantees exist because the generic pipeline can reach **any** file under a scan
root, driven by a path list that crosses an API boundary. That risk does not exist for a
closed-world operation whose targets are fixed in code. Weakening the generic pipeline (letting
safe mode permanent-delete some candidates) would have been the wrong repair: it would have
turned a structural boundary into a conditional.

## Decision

Add a **separate** code path, `reclaim.regenerable`, that does not call `apply_batch`, does not
read the scan index, and does not accept a path from any caller:

- **What it may touch (the allow-list, in code, not config):**
  - *Package-manager caches via the owning tool's own command*: `uv cache prune` (unreferenced
    entries only — never `uv cache clean`), `pip cache purge`, `npm cache clean --force`,
    `conda clean --tarballs --index-cache -y` (never `--packages`/`--all`, which can remove
    package directories hardlinked into live environments), `yarn cache clean`.
  - *Direct children of `%TEMP%` / `C:\Windows\Temp`* whose **newest** content is older than the
    7-day floor (the rule from #110: a directory's own mtime is meaningless).
  - *Crash dumps / WER report queues* under the fixed CrashDumps and WER roots, same age rule.
  - *Disk caches (`Cache`, `Code Cache`, `GPUCache`, Firefox `cache2`) of Chrome, Edge, Brave and
    Firefox*, only while that browser's process is not running. Never cookies, history, local
    storage, or extensions.
- **What it never does:** empty the Recycle Bin; purge or touch the vault; follow a junction or
  symlink (the link entry is removed, the target never); delete a tree containing `.git`,
  `.venv`/`venv`/`pyvenv.cfg`, `site-packages` or `node_modules` (reported for review instead);
  run a tool with `--force` past its lock; run anything outside the table in the module.
- **Per-delete re-checks at the moment of deletion:** a share-mode-0 `CreateFileW` probe
  (any other open handle ⇒ skip), reparse-point check, top-level realpath containment. Failure of
  any probe — including failure to enumerate running processes — is a **skip, never a pass**
  (rule 98a, fail closed).
- **Audit:** every item, plus every skipped/failed path (capped), is appended to
  `data/regenerable_audit.jsonl` with a run id; the summary line records logical bytes removed and
  the measured disk-free delta.
- **Deletion manifest:** an apply run also writes `data/deletion_manifests/<run_id>.jsonl`
  (`src/reclaim/deletion_manifest.py`): a header, one line per path actually removed (`path`,
  `size`, `mtime` UTC, `rule` = the item key, `kind` file|dir; a removed junction/symlink carries
  `link: true`), and a footer with counts, bytes, `truncated`, `incomplete`. A line is written
  only after the removal succeeded, from the lstat taken before it; a skipped, in-use, kept or
  failed entry is never listed. Native tools (uv, pip, npm, conda, yarn) delete their own files
  and Reclaim cannot list them without walking a cache that can be tens of GB before and after,
  so each gets ONE `kind: tool` line (command, root, bytes before/after, status), not a file
  list. Bounds: 100,000 lines and 64 MiB per run (past that only counts and bytes keep summing
  and the footer says `truncated` and how many were not listed); newest 100 run files and
  256 MiB in total (oldest removed first; rotation touches only regular files named exactly
  `<12 hex>.jsonl` directly in that folder, re-checks each right before the unlink, never the
  current run). It is an audit aid, not a gate: a write error is logged once, the clean
  continues, and the audit summary row says `manifest_incomplete: true`. Recording is
  incapable of affecting a deletion: the one hook every deleter calls and the module catch every
  `Exception` (an mtime before 1970 or a filename that is not valid Unicode is not an I/O
  error), entries are ASCII-escaped JSON, and an mtime that cannot be represented is written as
  `mtime: null` plus `mtime_raw`. The header's `trigger` is `one-click`, `auto-clean-manual` or
  `auto-clean-scheduled`. The file is created exclusively (an existing manifest is never
  overwritten), and a manifest folder that is itself a link/junction is neither written nor
  rotated (the run is flagged incomplete). A removed link counts under `links_deleted` with 0
  bytes, like the run report. The byte cap is exact to one line (written plus buffered lines
  are counted), plus the always-written footer. A dry run deletes
  nothing and writes no manifest. The dashboard's reviewed apply path is unaffected: it moves
  files into the vault/quarantine, which has its own `manifest.jsonl`.
- **Reporting honesty:** `bytes_removed` is *logical* bytes unlinked or the cache directory's
  shrinkage; for hardlinked trees (uv's cache) it can exceed what the volume gained, so the
  measured `disk_free_delta_bytes` is reported beside it, never instead of it.
- **Surfaces:** `POST /api/clean/regenerable` (`apply=false` previews; body has no path field and
  `extra="forbid"`), the one-click button in Simple mode, `reclaim auto-clean`, and the weekly
  scheduled task (B5).

### What this does **not** change

ADR-0023 is untouched and still true of the generic pipeline: `apply_batch` in safe mode is
Recycle-Bin-only, candidates are Tier B, blanket applies are refused, and
`evals/test_safe_mode_gate.py` still proves it. This ADR *adds* a second, narrower, separately
tested mechanism; it does not amend any of those guarantees. The generic review flow remains the
only way anything outside the allow-list is ever offered for deletion.

## Consequences

- One click on a fresh install frees real space for the categories with no human-judgement
  component, in safe mode, with no scan.
- A second delete path exists, so it must stay closed: `tests/test_regenerable.py` has teeth tests
  for "active cache skipped" (running browser, open handle, running tool), "aged cache cleaned",
  and "non-allow-listed path untouched" (documents, downloads, HF cache, programs, a similarly
  named `CrashDumpsNot`), plus junction-not-followed and fail-closed process enumeration. Adding
  an entry to the allow-list is a code change with a test, never a config edit.
- It runs unelevated (`reclaim.elevation.assert_not_elevated` is respected); roots that need
  administrator rights (`C:\Windows\Temp`, `ProgramData` WER) are reported `skipped_no_access`,
  not failed.
- **What did not work / known limits:** (1) *Superseded behaviour, kept for the record:* the first version skipped `uv cache prune` whenever any `uv` process was running, and on a workstation running several agent sessions that is most of the time, so the biggest cache (26.7 GB) was almost never cleaned. uv's cache lock exists precisely so a prune WAITS for in-flight installs instead of racing them, so the pre-skip was removed: `uv cache prune` now runs with `UV_LOCK_TIMEOUT` = `UV_LOCK_WAIT_SECONDS` (30 min, overridable via `RegenerableEnv.uv_lock_wait_seconds`) and a subprocess timeout 60 s longer, never `--force`. Only an expired wait is a skip: `skipped_in_use`, detail "waited 1800 s for uv's cache lock". uv runs last so every other item is finished and reported before the wait, and the one-click `POST /api/clean/regenerable` (`apply=true`) is a single-flight background job (202 + run id, 409 if one is running) polled through `GET /api/clean/regenerable/status`, so no HTTP request is held for up to 30 minutes; `apply=false` previews stay synchronous and never wait. pip/yarn/conda keep the busy-process skip. Measured 2026-10-01 whether they have a cache lock to wait on instead: **pip 25.1 has none** (source: `pip cache` code has no lock; only per-entry `filelock` inside the HTTP cache reader; scratch-cache test: purge takes 0.5 s, and with one cache file held open it removes the rest and exits 2 with a `PermissionError`, which is now classified `skipped_in_use`, not `failed`); **conda 25.5.1's** lock is a per-repodata-file byte lock (10 attempts, 1 s apart) that `clean --tarballs --index-cache` does not take, so there is nothing to wait on (conda.exe running is still a skip); **yarn is not installed here, NOT MEASURED** (kept as a busy-process skip). A scheduled caller must allow for the wait (its task time limit must exceed 30 min plus the rest of the run). (2) The share-mode-0 probe protects
  against deleting a file another process has open, but not against a process that opens a file
  immediately after the probe; the age floor and the closed-browser gate carry that residual risk.
  (3) Logical-vs-real byte accounting for hardlinked caches is approximate by construction.

## Alternatives considered

- **Let safe mode permanent-delete `package_caches`/`temp`/`crash_dumps` candidates.** Rejected:
  turns ADR-0023's structural boundary into a conditional and keeps a path-list-driven delete in
  the default mode.
- **Add a Tier A back for these categories in safe mode.** Same objection, and still scan-driven
  (a full-profile walk before the first byte is freed).
- **Empty the Recycle Bin after moving.** Rejected outright: it would destroy items the user put
  there for unrelated reasons.
- **Do nothing and keep the review flow.** Rejected: the review flow cannot free space in safe
  mode at all, which is the defect.

## Addendum: uv lock holder and the logon retry

*Added 2026-10-05. Does not change the allow-list, the delete paths, the safety gate or the
exclusions; it changes only WHEN the scheduled task runs and WHICH allow-listed tools it runs.*

**Problem.** Limit 1 above made `uv cache prune` wait up to 30 min for uv's cache lock instead of
skipping. A real scheduled attempt with `UV_LOCK_TIMEOUT` = 3300 s still never got the lock, and
the weekly trigger (Sundays 10:00) fires exactly when sessions are most likely to be running, so on
a busy workstation uv would be `skipped_in_use` every week.

**Verified lock semantics (2026-10-05, Restart Manager + `LockFileEx` probe, on the owner's
machine).** While a `uv run --no-project python -c "time.sleep(40)"` was alive, a non-blocking
EXCLUSIVE `LockFileEx` on `%LOCALAPPDATA%\uv\cache\.lock` was refused (error 33,
`ERROR_LOCK_VIOLATION`), a SHARED lock was granted, and Restart Manager listed that `uv.exe` pid as
the holder. So uv holds a shared lock for the entire lifetime of any `uv run` / `uv pip` /
`uv sync` process, not just while it touches the cache, and `uv cache prune` (exclusive) waits for
every such process to exit. At an idle moment the same lock was free.

**Not verified.** The identity of the process(es) that held the lock during the 3,300 s failure
cannot be recovered after the fact. BELIEVED (not measured): long-lived `uv run` processes of other
agent sessions. That is an inference from the semantics above, not an observation.

**Decision.** The task gets a second trigger, `LogonTrigger` for the current user with
`<Delay>PT3M</Delay>`, next to the weekly `CalendarTrigger` (`StartWhenAvailable` kept; the 45 min
`ExecutionTimeLimit` is NOT raised). Shortly after sign-in no session has started `uv` yet. Both
triggers run the identical command, so a sign-in run must be cheap and harmless:
`data/autoclean_state.json` (`reclaim.autoclean_state`, schema-versioned per ADR-0027, written
atomically via temp file + replace) holds `last_full_run_utc` and `pending_tools` (native tools
whose item ended `skipped_in_use`). For `auto-clean --apply --scheduled`:

| State | Run |
|---|---|
| missing / unreadable / corrupt / no `last_full_run_utc` / older than 6 days / in the future | the full regenerable tier, as before |
| recent and `pending_tools` non-empty | ONLY those tools (retry) |
| recent and nothing pending | nothing, exit 0, no toast |

After a run, a tool that ended `skipped_in_use` is added to `pending_tools`; a tool that ran and
ended any other way is removed (a retry run leaves `last_full_run_utc` alone; a full run sets it).
Corrupt state fails toward the full run, which only touches provably-regenerable caches. The retry
filter (`only_keys`) can only narrow the plan; unknown keys in the state file are dropped on read.
Dry runs and manual (non-`--scheduled`) runs never read or write the state.

**Consequences / limits.**
- A retry still waits for the same lock; it merely runs at a moment when it is likely free. If the
  user signs in and immediately starts `uv run`, it can still expire and stay pending until the next
  sign-in or the next full run.
- **Cadence drift.** A full run at sign-in (state older than 6 days) moves the weekly cadence to
  whenever the user signs in: a full run on, say, a Tuesday makes the following Sunday run a
  no-op (or a retry), so full runs are roughly 6-7 days apart, not strictly weekly.
- **`failed` tools are not retried.** A full run stamps `last_full_run_utc` even when some native
  tools ended `failed`; only `skipped_in_use` is retried, so a failed tool waits for the next full
  run (the state is still not stamped by a run that violates the `excluded_applied` invariant).
- Already-registered tasks keep their single weekly trigger until re-registered (`register_task`
  uses `/f`, so toggling the Settings switch off and on re-registers with both). Nothing
  re-registers on app start.
- Rejected: `--force` or killing `uv` processes (ADR-0034's rule is to wait, never race). Not
  taken: raising `ExecutionTimeLimit` or the wait further; the 3,300 s attempt shows a longer wait
  does not help while the lock holders are long-lived.

## Addendum: pytest temp (opt-in, off by default)

**What.** A new category `pytest_temp` deletes whole `%TEMP%\pytest-of-<user>\pytest-<N>` basetemp
directories whose NEWEST content (live recursive scan, the same rule #110 uses for aged TEMP; a
directory with one recent file inside is not old whatever its own mtime says) is at least
`PYTEST_TEMP_MIN_AGE_SECONDS` (7 days; `>=`, so exactly 7 d qualifies, same as aged TEMP) old.
Unit of deletion is one `pytest-<N>` directory (`fullmatch` on `pytest-[0-9]+`). `pytest-current`,
anything else in the parent, a link or file named like a basetemp, and the `pytest-of-<user>` parent
itself are never candidates; reparse points are never followed (a link *inside* a basetemp is
unlinked, its target untouched, as for every other category).

**Safety checks, per directory, all-or-nothing.** (1) user exclusions (`subtree_exclusion_match`,
ADR-0039) -> `excluded`, status `skipped_excluded` when nothing else happened; (2) the existing
guard names (`.git`, venv, `node_modules`) -> left for review; (3) on apply, every file is probed
with the same `has_open_handle` the other categories use and ONE open or un-probeable file skips the
whole directory when the handle is present at probe time (`skipped_in_use`, with a reason; a detector that raises is treated as in use,
fail-closed); (4) ADR-0036: the directory is re-scanned after the (slow) handle probe and immediately
before the delete, and kept if anything is newer; each file is again re-stat'ed against the age floor
as it is unlinked. A dry run does NOT probe handles (that would open every file); it reports what the
apply path would attempt.

**The ownership caveat, and the decision.** A pytest basetemp is shared by every project the user
runs pytest for, and the directory records nothing about which project created it. Reclaim therefore
cannot prove that a given `pytest-<N>` is not a run of a project on the user's `[exclusions]` list.
Decision: the category is **off by default**. `[regenerable] pytest_temp = true` (config file only;
no Settings toggle) is the only thing that lets `--apply`, the weekly task or the dashboard's one-click
clean touch it; with the flag off the item is not even planned (not listed, not deleted). To preview
without opting in, `reclaim auto-clean --include-pytest-temp` adds the item to a DRY RUN only
(`pytest_temp_mode = "report"`: even if `apply` were forced the runner downgrades to a report, and
the CLI refuses `--apply --include-pytest-temp` without the config flag, exit 2). Each report line
states that ownership is unknown. **Exclusions only help partially:** `project_names` and path
patterns are matched against every path inside the directory, so a run whose file or directory names
embed the project name is skipped, but a run that merely used `tmp_path` fixtures with generic names
cannot be matched; the user can protect those only by writing a `[safety] deny` path pattern for the
folder (or by leaving the flag off).

**Races after the probe.** A handle, touch or working-directory process that appears AFTER the
probe is not caught by (3): the rescan keeps a touched dir (`skipped_in_use`, "touched since it
was planned"), and if the delete phase still leaves the top-level dir behind (an in-use file, or
a process whose cwd is inside it, which leaves an empty skeleton) the item is `skipped_in_use`
with a detail naming the dir and why. `cleaned` is never reported while any qualifying dir
remains (even if other dirs were removed; bytes/files removed are still counted).

**Name matching limits.** Exclusion name tokens match literally: a hyphen does not match an
underscore (`my-proj` does not match `test_my_proj0`), so pytest's own sanitised test-dir names
usually escape `project_names`. As for aged TEMP, a `%TEMP%` that has been re-pointed
(junction) is followed.

**A change to aged TEMP that this required.** Before this addendum the generic aged-TEMP category
could delete `%TEMP%\pytest-of-<user>` wholesale whenever every file in it was over 7 days old, which
contradicts "off by default". Aged TEMP now always skips direct children named `pytest-of-*` (noted
in its `detail`), whether or not the new category is on.

**Consequences / limits.** A basetemp holding a virtualenv is left for review (the common
"venv built inside tmp_path" test pattern), so it never frees that space. How much it frees depends entirely on
the machine (see the PR that added this for a metadata-only dry run on one).

## Addendum: Upgrade path

*Added 2026-10-05. Closes the last Consequences bullet of the addendum above (an existing install kept a single-trigger task until the user toggled Settings off/on).*

**Decision.** `reclaim auto-clean --reconcile-task` (mutually exclusive with `--apply`/`--dry-run`; cleans nothing) reads `[autoclean] enabled` from the user's `config.toml`. Enabled: `register_task()` (schtasks `/f`, so an old single-trigger task is replaced by the current weekly + logon definition). Disabled or no config: no schtasks call at all and no task is created. Source/dev run: message, exit 0. Real failure (schtasks error, invalid config, elevated): actionable message on stderr, exit 1, details in `task_registration_diagnostic.log`. Safe to repeat. `packaging/reclaim.iss` runs it from `[Run]` on every install and upgrade, in `{app}`, with `runhidden nowait skipifdoesntexist runasoriginaluser`. Inno does not fail an install on a `[Run]` exit code (BELIEVED from Inno's documented behaviour, not exercised here), so a failure never blocks the install; the Settings toggle remains the manual path.

**Account.** Setup is `PrivilegesRequired=lowest`, so the disk-space task step (`RegisterDiskSpaceTask`, `[Code]`) already runs as the installing user. `runasoriginaluser` keeps the new step on that same user even if Setup were launched elevated, because the task is a per-user `InteractiveToken` task and `auto-clean` refuses to run elevated.

**Uninstall.** The uninstaller (`UnregisterAutoCleanTask`) also deletes `Reclaim Weekly Auto-Clean (<user>)`, with the same BM3 guard as the disk-space task (only if absent or pointing at this install's exe), failure ignored; without it the task outlived the exe and every upgrade re-registered it.

**`--json`.** `--reconcile-task --json` writes exactly one document on every path, via the same helper and vocabulary as the `--json` contract of `auto-clean` (human text to stderr, exception class name only in JSON). Two additions for its success path: status `ok` and reason `task_registered`; a source run maps to `skipped`/`nothing_to_do`, a schtasks failure to `error`/`run_failed`.

**Changed 28 Dec 2026 (owner decision): Windows' own switch counts.** Installing build 19 turned the weekly clean back on after it had been disabled in Task Scheduler, because the new definition always said "enabled". Now one rule (`growth_schedule.plan_reconcile`) covers the weekly clean, the growth snapshot and the low-disk check on every install and upgrade: disabled in Windows stays disabled (the definition is still brought up to date); off in the app (`[autoclean]`, `[growth]`, `[notifications]` `enabled`) means no task, so a leftover one is removed; on in the app means registered with every trigger. Turning the setting on in the app is an explicit choice and enables the task again. If the task cannot be read, it is left as it is. The low-disk check moved from the installer script to the app for this (`disk_schedule.py`, `check-disk-space --reconcile-task`), so the Settings switch now adds and removes its task too. This replaces two older rules: "Disabled: no schtasks call at all" above, and the growth snapshot's "registered whatever `[growth] enabled` says". With `--json` there are two more reasons: `ok`/`task_disabled` and `skipped`/`task_left_alone`.

**Not verified.** A real installer upgrade over a real old task, and a real uninstall, have not been run; the tests use an injected fake schtasks and a static parse of the `.iss`.

## Addendum: Hermetic tests

**Incident.** An independent verifier's probe ran a `regenerable` apply under pytest with only
`TEMP` redirected; `local_appdata` and `home` still pointed at the real machine, and the apply
deleted the owner's real Chrome/Edge/Brave/Firefox `Cache`/`Code Cache`/`GPUCache` directories under
`%LOCALAPPDATA%`. The tier's own safety (allow-list, age floor, open-handle probe) worked as
designed; the failure was that nothing stopped a test from handing it the real roots.

**Decision.** Two independent layers. (1) The repo-root `conftest.py` has an autouse fixture that
points every profile root variable at pytest's basetemp for every test (`tests/` and `evals/`), and
captures the real values once at import. (2) `reclaim.safety_env` is called from every destructive
choke point (`regenerable._delete_one_file`/`_delete_tree_contents`/`_remove_reparse_entry`, the
pre-flight of `run_regenerable_clean(apply=True)`, `executor.unlink_clear_readonly`/
`rmtree_reparse_point_safe`/`_atomic_move`/the Recycle Bin call, `anthropic_key_store.delete_key`)
and from the real subprocess runners (`regenerable._run_command`, `run_schtasks`, `run_powershell`,
a genuine `windows_toasts`). Under pytest (`PYTEST_CURRENT_TEST` set OR `pytest` in `sys.modules`)
a target resolving under a real root is refused with `RealProfileAccessError`, a `BaseException` so
that the per-item `except Exception` isolation cannot turn it into a "failed item". Outside pytest
it is a no-op. `RECLAIM_TEST_ALLOW_REAL_PROFILE=1` bypasses it for deliberate manual use.

**Consequences / limits.** The two tests that drive the real Task Scheduler are skipped unless
that opt-in is set. `SYSTEMROOT` is not redirected (Windows and child interpreters need it), so
`C:\Windows\Temp` is protected by the guard, not by the redirect. A subprocess a test spawns is
not covered by the in-process guard. The guard is a backstop, not a licence to skip the redirect.

**Enforced, not asserted (follow-up).** An independent verifier showed the original "every
destructive path is guarded" claim was false: config/state/manifest/log writers, `store_key` and
the `ScanIndex` DELETE/VACUUM paths (reached via `index-prune --apply`, default DB path
cwd-relative) were unguarded. They now call the guard, and `tests/test_all_mutating_sites_guarded.py`
makes the claim a failing test: it parses every `src/reclaim/**/*.py`, finds each mutating call
(`os`/`shutil`/`Path` file operations, write-mode `open`, `tempfile`, `sqlite3.connect`, mutating
SQL, `subprocess`, `send2trash`, `winreg`, mutating `ctypes.windll` calls, logging file handlers)
and requires a guard call earlier in the same function or an in-test `ALLOWLIST` entry keyed
`file:function` with a reason; a stale allowlist entry also fails. The allowlist has two
categories: read-only subprocesses (`git rev-parse`, `git status`) and SQL on a connection that
only a guarded constructor (`ScanIndex.__init__`, `ImageEmbeddingCache.__init__`) can open; the
one exception is `notifications.ensure_toast_aumid` (the toast sender registration, #158), which
returns before touching `winreg` whenever `PYTEST_CURRENT_TEST` is set. Limits:
the scanner is lexical (a guard in the function, not proof it covers the right path), and a
`Path.open(mode_variable)` is not detected.

The two real-scheduler tests are run in CI by `.github/workflows/real-task-scheduler.yml` (manual,
weekly, and on PRs touching the scheduler code, its tests or `packaging/reclaim.iss`) on a throwaway
GitHub runner with the opt-in set on that one step only. It is not a required check.

**Changed 29 Dec 2026 (owner decision): the Settings switches check who owns the task, and say what is left.** The weekly-clean switch used to create or delete the task by name alone, so a second install (or a source run) could take over or remove the task of the first. It now uses the same rule as an upgrade (`growth_schedule.switch_task`, shared with the low-disk alert). Another install's task, or one that cannot be read, is left alone: turning on is then refused with the reason, turning off is saved and the page says a task was left. If Windows refuses to delete the task when a switch is turned off, the setting stays off (every scheduled command reads it first and does nothing) and the page names the task and where to delete it. Before, the low-disk switch only logged this, and the weekly one reported an error and put the switch back to on although the setting was off.

## Addendum: what is left of a repository

*Added 2026-12-30.*

**Found.** One %TEMP% held 6,929 folders of a project's test, the oldest from 9 October, about a third of
all folders on the disk's index. Every weekly clean had left them "for review", because each held a folder
named `.git`. All but 68 were not repositories any more: Windows' own Temp cleaning (Storage Sense) had
deleted the ordinary files, `HEAD` and the checked-out files included, and had left the folders and git's
read-only object files. Whoever runs git in tests and has Storage Sense on collects these for ever.

**Decision.** Aged %TEMP%, crash dumps and pytest folders still leave alone everything that holds a
repository, a virtualenv or a `node_modules`, with two exceptions:

1. A tree without one single file or link. Nothing can be lost. The usual 7 days apply.
2. The wreck of a repository: every file left in the whole tree has the exact name of one of git's
   read-only files (object, pack with its indexes, commit graph) and lies in the `objects` of a git folder
   that has `refs` but no file or link of its own, so no `HEAD`, without which git does not accept it. It
   goes after **30 days** without any change, not 7: the objects can be the last trace of a commit, and
   `git fsck --lost-found` could still bring one back. Each file is asked for the same 30 days right before
   it goes.

One other file, one link, one folder that cannot be read, a `.git` that is a file (a worktree) or a link,
any other guarded folder: all of it stays, as before. Exclusions and the open-handle probe are unchanged,
and the manifest lists what went.

**Found by the independent check of the first version, and fixed here.**

- Only names *inside* a Temp entry were compared. `git init` in %TEMP% itself, a bare clone there (`x.git`),
  or `%TEMP%\node_modules` was removed after 7 days, in every earlier version too. The entry's own name now
  counts, for a file or a link too, and a bare repository is recognised by its `objects` and `refs`.
- A local `git clone` shares its objects with the repository it came from (hard links), and the read-only
  mark belongs to the file, not to the name. Clearing it to delete the clone's name made the objects of the
  user's own repository writable. A file with more than one name is now removed without touching the mark.
- Files that only look like git's (`objects\pack\pack-2024.docx`) counted as objects.

**Limits.**

- `git clone --shared` or `--reference` makes a repository that keeps using the objects of its source. If the
  source is in %TEMP%, Windows has wrecked it, and nothing in it changed for 30 days, the clean removes it and
  that other repository breaks. Nothing in the source shows that something depends on it.
- An intact old repository in %TEMP% still stays for review, with Storage Sense off too: nothing tells a
  test's repository from one somebody parked there.
- A wreck counts from the day Windows emptied it, because that changed its folders' dates. Until it goes, it
  is read in full on every run.
- If somebody puts the repository back while the wreck is being removed, objects can be gone already. From
  the moment its `HEAD` is there the rest stays, folders and submodules included; `HEAD` is looked for right
  before each delete. Another file in the git folder counts only when that folder is listed. The `HEAD`
  itself stays, like every file that came after the look, whatever its date (31 Dec 2026): only the objects
  the look found a place for may go, and from a tree where it saw no file, no file goes. That holds for this
  run. What is left is judged afresh by the next one, and without a `.git` around it an old file goes after 7 days.
- A folder that is swapped for a link while the clean runs is left alone: it and those above it, up to the
  entry itself, are checked right before it is opened, before each file in it goes and before it is removed.
  Between that check and the next step a few microseconds remain.
- A link that arrives after the look is removed as a link, never its target, once its own date is old enough.
- A bare repository that lost its `refs`, its `HEAD` and has only `objects` left is an ordinary old folder: 7 days.
- A folder with `objects` and `HEAD` counts as a repository without `refs` too: `git pack-refs` empties `refs`,
  and a copy that leaves out empty folders then has none.
