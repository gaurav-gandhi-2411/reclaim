# Detached heavy jobs (`detached_job.py`)

Use this for every heavy job a Claude Code session starts on this machine: an installer build, a
full `scripts/verify.py`, a soak, a real-machine dry run, a profile on a scratch index copy.

## Why

Claude Code stops the process tree of a session's background shells when the machine runs short
of memory (the "low-memory reaper"). In the 2026-10 autonomous run that stopped every build and
every full verify, including jobs that were only waiting for RAM: the #190 dry run, two full
verifies and build 12. A reaped job may not be restarted by the session on its own.

`detached_job.py launch` registers the job as a one-time **per-user scheduled task** and runs it at
once. The Task Scheduler service starts it, so it has no ancestor in any Claude Code shell, and a
reaper event, a stopped background shell or the session ending cannot reach it. No admin rights
are needed (LeastPrivilege, the user's interactive token). It is a scheduled task you can see in
Task Scheduler as `ReclaimJob-<name>`; it deletes itself a day after its end boundary, or at once
with `forget`.

## The watchdog (inside the job, not in the session)

| check | default | what happens |
|---|---|---|
| start gate | free RAM >= 8 GB (`--start-ram-gb`; refused below the floor of the job's `--kind`: 8 for `build`, the default, 3 for `soak`) and every disk floor met, 3 samples in a row, `--gate-seconds` 20 apart | waits; gives up after `--wait-max-min` (600, must be under the time limit) with state `gave_up` |
| disk floors | `--disk C:=20 --disk D:=50` (repeatable) | crossing one while running aborts; an unreadable drive counts as crossed |
| RAM while running | free RAM < `--abort-ram-gb` (2; at least 0.5) for 2 samples in a row, `--sample-seconds` 15 apart | aborts |
| time limit | `--limit-hours` (12) | Task Scheduler ends the task: the runner dies and the Job Object ends the command, but there is no cleanup and no `END` line, so `status` shows it as stale, then records it as orphaned once proved |

Both periods are capped at 60 s: a longer one would leave the job unwatched between samples. The
launcher and the runner run the same validation, so a hand-edited `spec.json` cannot lower a
floor; a malformed one ends the job with `state=error` and an `END` line.

**Why the running floor is 2 GB, not 8.** The 8 GB floor is the bar for *starting* heavy work,
and it is unchanged. A build or verify then uses several GB itself, so a running floor of 8
would abort nearly every job on its own memory use. The running floor exists to stop the
machine from running out (the reaper fired at 3.6-4.3 GB free last run, with other sessions'
jobs holding the rest). The value is a flag; raise it for a job that must yield sooner.

**Why a soak may start at 3 GB.** A soak runs the installed app and nothing else, and the app
stayed under 1 GB resident in every soak so far, so the 8 GB build bar only made it wait: on 31
Oct a soak waited its full 180 minutes at 4.3-4.9 GB free and gave up without starting. Declare
it with `--kind soak --start-ram-gb 3` (GG decision, 31 Oct 2026). The kind is recorded in
`spec.json`, an unknown kind is refused, and a spec without one is a build, so nothing else can
start below 8 GB.

**Kinds and who gets a toast.** `--kind` is `build` (the default), `install`, `verify` or `soak`.
`build`, `install` and `verify` share the 8 GB floor; `soak` has 3 GB. A failed job of ANY kind
keeps its `failed\` folder and MANIFEST, but the desktop toast ("Reclaim background job
failed") is shown only for `TOAST_KINDS = ("build", "install")`, the jobs the owner acts on. For
any other kind, MANIFEST says `toast: skipped (kind=verify)` and `runner.log` says the same.
**Launch every full test run, mutation run, measurement job and other verify with
`--kind verify`** (and a soak with `--kind soak`); a launch that leaves the kind off is a build
and will toast on failure. That default is deliberate: a missing or unknown kind in an old spec
fails toward telling the owner. A soak is a test, so it does not toast either. A `cancelled` job
never toasts, whatever its kind.

**Abort.** The command runs in a Windows Job Object with kill-on-close, so the whole tree ends
together (`taskkill /T` is the fallback). Only once the child is confirmed gone, the entries
in each `--cleanup` dir are deleted:
- a cleanup dir must **not exist** when the job starts (checked at launch and again by the
  runner): the job creates it, so nothing else writes there and everything in it is the job's.
  Point a build's output at a fresh dir if you want its partial output removed on abort;
- it must be absolute, strictly inside `D:\reclaim-build`, not the jobs dir or a parent of it,
  and not a junction, checked at launch and again at abort (after resolving links);
- an entry that is, or holds, a junction or symlink, or cannot be read, is **not** deleted; it is
  logged as `REFUSED` and left for a person;
- its resolved path must be its written path, so a junction the job made on a parent folder
  at runtime cannot point the delete at another folder's files;
- if the kill is not confirmed, the cleanup is skipped and logged;
- every listing and deletion is written to `runner.log`.

The job never starts without its Job Object. If the runner dies (the time limit, logoff, a
reboot), the Job Object ends the command with it; there is then no cleanup and no `END` line,
and `status` reports the job as stale (and records it as orphaned once that is proved, see
"Orphaned jobs"). A task re-run on the same job dir is refused.

**Limits** (data-safety pass 3; the job runs as you, so these guard against mistakes, not a
hostile command):
- give each job its **own** cleanup dir, never one shared with or nested in another running
  job's: launch refuses a dir that exists, but two jobs launched before either creates its dir
  are not checked against each other, and an abort would delete the other job's output there;
- the kill is confirmed on the command itself; the Job Object ends its descendants, but a
  process the command starts *outside* the Job Object (through Task Scheduler, a service or
  WMI) is not tracked;
- the runner's own files (`status.json`, the logs) live in the job dir; the status temp file
  is unlinked before each write, but the job could still redirect the logs with links.

## Success check: rc 0 is not success

A job declares what success looks like, and `launch` refuses a job that declares nothing:

- `--expect-file PATH` (absolute, repeatable): when the command ends, the file must exist,
  differ (mtime or size) from what was there just before the command started, and have an
  mtime inside the run (2 s of filesystem slack each side). So a file that merely already
  existed does not count, however recent or future-dated, and neither does an old installer
  copied into place with its old mtime. Its size, mtime and SHA-256 are recorded in
  `status.json` (`artifacts`) and `runner.log`.
- `--expect-line TEXT` (repeatable): some line of `output.log` (the command's own stdout and
  stderr, read as UTF-8) must contain the text. Pick a line only the success path prints, and
  one the command does not echo back: `cmd` with echo on prints `if ... echo ALLGOOD` before
  it runs it. Good choices: the `==> DONE.` the installer build prints last, or
  `OK: all checks passed` from `scripts/verify.py`.

rc 0 with every check met ends `state=done`; rc 0 with any check unmet ends **`state=suspect`**
with the unmet checks as the reason (and `status` exits 1); a nonzero rc is `failed` whatever
the checks say. Why: build 12's first try ran `cmd.exe C:/ ...` (see below), and `cmd` with no
`/c` opened a prompt, read end-of-input and exited 0, so the job reported `done` having built
nothing. Only reading `output.log` caught it.

## Failure evidence: a job that does not end `done` keeps its logs and (build/install) toasts

Build 15 (3 Nov 2026) ended `failed` (rc 1) in the Nuitka stage. The job's own `output.log`
stopped at `[5/6] Running Nuitka`, because the build writes Nuitka's output to
`packaging\build\nuitka_build.log` and `.stderr` *inside its checkout*. That checkout was a
scratch clone under `%TEMP%\claude`, deleted by the session 11 minutes later, so the cause was
lost, and nobody was told the build had failed.

Now every end other than `done` and an operator `cancelled` (`failed`, `aborted`, `gave_up`, `error`, `suspect`, and an
`orphaned` job when `status`, `forget` or the next `launch` proves and records it, see
"Orphaned jobs") does this. Every step is best effort and in its own `try`: one that fails is
named in the notes and the next still runs, and the end state is recorded once (a second
finish, or a later `status`/`forget` on a recorded job, makes no second dir and no second toast).

1. It makes a fresh `D:\reclaim-build\failed\<name>\`, or `<name>-2`, ... if an earlier failure
   under that name is still there. A kept failure is never overwritten.
2. It copies `spec.json`, `status.json`, `runner.log` and `output.log` first. These are copies:
   the job dir keeps its own files, so `status` still works.
3. It copies every `--evidence PATH` (repeatable, absolute; a file or a tree) into
   `evidence\<i>-<name>`. Junctions and symlinks are never followed. The copy stops at
   256 MB per job; once that budget is spent, or 100,000 entries have been visited, the walk
   ends with ONE `STOPPED` note (not one note per file) and the rest is not visited. An
   evidence path that is, contains or sits inside `D:\reclaim-build\jobs` or `...\failed` is
   refused at launch and by the runner (it would copy the failure dir into itself).
4. It writes `tail-200.txt`, the last 200 lines of `output.log` (the command's stdout and
   stderr, interleaved) and of every evidence file; for an evidence file the abort's cleanup
   already deleted, the tail is taken from the kept copy.
5. For a `build` or `install` job (and a spec with no kind) it shows a Windows toast: "Reclaim
   background job failed", with the job name, state, reason and the folder. Other kinds show
   none and record `toast: skipped (kind=...)`.
6. It writes `MANIFEST.txt` with every note, including the evidence-copy notes (an abort also
   writes those alone to `evidence-notes.txt`) and the toast's result. An evidence copy that
   did not keep everything ends with an `INCOMPLETE` note.

**An abort copies the evidence before its cleanup deletes partial output, and runs the cleanup
only if every declared evidence path was kept in full.** A job with `--cleanup` must declare
its logs with `--evidence` (launch refuses it otherwise): everything new in a cleanup dir is
deleted on abort, and only declared evidence is kept first. Declare a log in a cleanup dir by its
real name: a declared path INSIDE a cleanup dir that does not exist makes the copy incomplete
(the real log there may have another name). A declared path outside every cleanup dir whose own
`lstat` says it does not exist has nothing to keep. Any copy error (including a destination
path too long, or a source that vanished mid-copy), a file skipped (a link, over the cap), or a
walk stopped by the budget makes the copy incomplete. A log the job writes in a cleanup dir
under a name nobody declared is still deleted on abort. Then the cleanup is skipped: `runner.log` says `cleanup SKIPPED: the
declared evidence was not kept in full`, the `status.json` reason (and so the MANIFEST and
toast) ends with `cleanup skipped: evidence not kept in full, partial output left in place`,
and the partial output stays where it is (the safe direction; a person removes it). If the
failure dir cannot be made at all, the same happens. No `--cleanup` dir
may be, contain or sit inside `D:\reclaim-build\failed`. Nothing in this script deletes from
`failed\`: a person removes a folder once they have reviewed it. A toast that cannot be shown,
or a `failed\` that cannot be written, is logged; the job still ends with its state, and the
toast then names the job dir instead. Text that XML cannot carry (control characters, a lone
surrogate from an odd path) is replaced by `?` in the toast.

The toast is sent through Windows PowerShell 5.1, under its own registered app identity, because
the runner is standard-library only. The job runs with the user's interactive token, so the
toast appears on the signed-in desktop.

**A build declares its own logs as evidence**, and clones onto D:, not into `%TEMP%\claude`:

```powershell
--evidence D:\reclaim-build\b16\packaging\build\nuitka_build.log `
--evidence D:\reclaim-build\b16\packaging\build\nuitka_build.log.stderr `
--evidence D:\reclaim-build\b16\packaging\build\nuitka_build_telemetry.csv
```

## Cancelling a job on purpose (`cancel`, state `cancelled`)

**Only genuine failures toast.** A job someone stops deliberately (a verify superseded by a
newer commit, a build started by mistake) is not a failure and must not raise "Reclaim background
job failed". The runner owns the child, so a cancel is a request, not a kill:

```powershell
& .venv\Scripts\python.exe packaging\detached_job.py cancel verify-bff0752 --reason "superseded by 1a2b3c4"
```

- `cancel NAME [--reason TEXT]` validates NAME like `status`/`forget` (a literal job name inside
  `D:\reclaim-build\jobs`), refuses (exit 1, message on stderr) a job that does not exist or has
  already ended (any terminal state, `cancelled` included), and otherwise writes
  `D:\reclaim-build\jobs\<name>\cancel.request` atomically (JSON: `requested` time, `reason`,
  `requested_by_pid`) and exits 0. It ends nothing itself and never uses a process-wide kill.
- The runner looks for the file on every start-gate iteration and on every watch sample, so a
  waiting job never starts (noticed within one gate period) and a running job is noticed within one `--sample-seconds`
  (no extra loop; `Runner.kill` ends the child tree, the same PID-scoped kill an abort uses).
  The job then ends `state=cancelled` with the reason `cancelled by operator: <reason>`. If
  the kill cannot confirm the child tree is gone, the job ends `aborted` instead and keeps its
  evidence and toasts: a child that may still run unwatched is a genuine problem, not a
  quiet stop.
- A cancel never relabels a real outcome: a child that exits on its own before the request is
  seen is judged as usual (`done`, `failed`, `suspect`). That holds in the race too: when the
  request is seen the runner first polls the child, and after its kill it reads the exit code
  (the Job Object kill sets 0xC0DE; the taskkill fallback gives 1, and the runner records which
  path ended the child), so a child that ended on its own in between keeps its own outcome,
  whatever its code, and a real failure still toasts. Only on the taskkill fallback path is an
  exit 1 in that window read as our kill.
- A cancel deletes nothing: `runner.log` says `cleanup SKIPPED: cancelled by operator; partial
  output left in place`. It makes no `failed\<name>` folder and shows no toast; the `END
  state=cancelled` line is still written.
- `status` reports `cancelled` as finished, not done (exit 1, like `failed`); `forget` accepts it
  like any finished job. Every other non-`done` end is unchanged: it keeps its evidence, and
  toasts only for a `build` or `install` job (a `verify` or `soak` job keeps the evidence, no toast).
- `cancel` refuses (exit 1, nothing written) a job whose `spec.json` lacks `"cancel": 1`, which
  every job launched by this version records: an older runner ignores `cancel.request`, so the
  message says "this job's runner predates cancel; it will not see the request". It also refuses,
  with nothing written, a `status.json` too deeply nested to parse (`status` does the same).

## Launching from Git Bash

Git Bash rewrites POSIX-looking arguments before Python sees them: `/c` becomes `C:/`,
`/tmp/x` becomes `C:/Users/<you>/AppData/Local/Temp/x`, `--out=/d/x` becomes `--out=D:/x`.
`-I/c/x` becomes `-IC:/x`, and a path list `/c/a:/c/b` becomes `C:\a;C:\b`. That last shape
cannot be told from a real Windows value, so `launch` decides from the environment, not the
argv: started from Git Bash (`MSYSTEM` set) it refuses unless `MSYS_NO_PATHCONV=1` or
`MSYS2_ARG_CONV_EXCL='*'` is set (both were checked to keep `/c` intact), or you launch from
PowerShell. As a backstop for a hand-edited spec, `launch` and the runner also refuse any
command argument, `--cwd`, `--cleanup`, `--expect-file` or `--evidence` holding a drive letter followed by a
single `/` (a URL's `://` is fine). That refuses legitimate forward-slash paths too
(`python C:/x/y.py`): write Windows paths with backslashes. `tests/test_detached_job.py` runs a
real Git Bash both ways: with `MSYS_NO_PATHCONV=1` the stored command equals what was typed,
and without it the launch is refused and nothing is written. A second test checks that the argv a child receives from the
runner equals the launched argv exactly (spaces, quotes, a trailing backslash, `&|<>^`, `%VAR%`,
an empty argument, non-ASCII).

## Use

From the repo root, with the venv's Python (the runner itself uses only the standard library):

```powershell
& .venv\Scripts\python.exe packaging\detached_job.py launch --name verify-bff0752 --watch `
    --kind verify --cwd D:\reclaim-build\tmp\verifyexp_bff0752 --expect-line "OK: all checks passed" -- `
    C:\Users\gaura\ml-projects\reclaim\.venv\Scripts\python.exe scripts\verify.py
& .venv\Scripts\python.exe packaging\detached_job.py status verify-bff0752
& .venv\Scripts\python.exe packaging\detached_job.py forget verify-bff0752   # after it ends
```

`status` exits 0 for `done`, 1 for `failed`/`aborted`/`gave_up`/`error`/`suspect`/`orphaned`/
`cancelled` (a recorded end state), 2 while waiting or running, 3 for `stale` (the runner stopped sampling:
no heartbeat for 3 periods plus a minute, or no status at all that long after launch) and 4 for
`orphaned` proved and recorded by that very call (below). Everything is under
`D:\reclaim-build\jobs\<name>\`:

| file | content |
|---|---|
| `spec.json` | the command, every threshold and the success checks |
| `status.json` | state, child PID, last free RAM, heartbeat, end reason, expected artifacts with their SHA-256 |
| `runner.log` | gate samples, running samples, abort and cleanup lines, and a final `END state=... rc=...` line |
| `output.log` | the command's stdout and stderr |
| `cancel.request` | only while an operator cancel is pending or after one (see "Cancelling a job") |

**Being told when it ends.** Task Scheduler runs the job, so its end reaches nobody by itself:
build 19 finished at 20:44 on 28 Dec 2026 and was noticed at 23:35. `launch` therefore refuses to
start without `--watch` or `--no-watch`. With `--watch` it stays until the job ends, prints the
result and exits like `status`. Run it as a background task of the session (Claude Code:
`run_in_background`), and that task's completion is the notice. The watcher does no work, so if it is
reaped only the notice is lost, and its own end is reported too: start `wait NAME` again. A job
that is proved dead ends the watch with exit 4 at the stale limit; one that only stops reporting
ends it with exit 3 five minutes later.

A `--name` can be used once.

## Orphaned jobs (runner died, status.json still says running)

A killed runner (logoff, reboot, the time limit, an end-task) leaves `status.json` non-terminal
forever, and `forget` used to refuse it, so its scheduled task could never be removed with the
tool (job `scanfresh12`, 31 Oct 2026: state `running`, runner and child dead, last heartbeat
18:23). A job is **orphaned** only when ALL of these hold:

1. the stored state is non-terminal;
2. the heartbeat is older than the stale limit (3 periods plus a minute);
3. `runner_pid` from `status.json` is not alive (Win32 `OpenProcess` with query-only access +
   `GetExitCodeProcess` != STILL_ACTIVE; nothing is signalled or ended);
4. the task `ReclaimJob-<name>` is not Running (`schtasks /Query /TN ... /FO CSV /NH /V`, the
   Status column; only an English `Ready`/`Disabled`/`Could not start` row for exactly that task
   proves "not running").

It fails closed: a missing or non-integer `runner_pid`, an unreadable heartbeat or spec, a failed
or garbled query, an unrecognized (e.g. localized) status, or an access error other than
"denied" all mean "cannot tell", which is **not orphaned**. **PID reuse:** if Windows has given
the dead runner's pid to another process, the pid reads as alive and the job is treated as not
orphaned. That is deliberate (the check never compares process identity), so such a job stays
`stale` until the pid is free; the cost is a refusal, never a wrong removal.

- `status NAME` on a proved orphan **records it** exactly as `forget` does (below: terminal
  `status.json` first, then `END state=orphaned`, the failure dir under `failed\` and the
  toast), prints `state: "orphaned"` plus `orphan_proof` (the facts) and exits 4 instead of 3.
  Only proof records: a stale job that is not proved prints `stale` and `orphan_unproven` (why)
  and writes nothing. If the record cannot be written it prints `stale` and says so (exit 3).
  Idempotent: the terminal state is written before the logs are kept and is what every later
  `status`/`forget`/`launch` keys on (exit 1, no new dir, no new toast). Two commands racing on
  the same orphan are caught by the re-read of `status.json` before the write, not by a lock;
  three or more racing at once can, rarely, record it twice (a second `<name>-2` dir and toast;
  nothing is deleted).
- `launch` records every other job it can prove orphaned before it registers the new task (same
  proof; a terminal or fresh-heartbeat job is skipped before any process or task query, and a
  job it cannot prove is left for `status`). It never fails the launch.
- `forget NAME` on an orphan first rewrites `status.json` as terminal (`state: "orphaned"`,
  `orphaned_from`, `reason` = the proof, `ended`; every old field and the old heartbeat kept),
  appends `END state=orphaned` to `runner.log`, keeps the logs and toasts (unless `status` or
  `launch` already did), and only then deletes the task. If the status write fails the task is
  not deleted. A non-orphaned non-terminal job is still refused, with the reason.
- A job started with `--watch`, or followed with `wait`, has its dead runner noticed, recorded and
  toasted by that watcher. With `--no-watch`, or once the watcher itself has ended (reboot,
  logoff), nothing notices on its own: the failure is recorded when someone next runs `status`,
  `wait`, `forget` or `launch`.
- Nothing is killed and no job file is deleted; the child of a dead runner is not looked for.

## Proof (2026-10-30, on GG's machine)

The run log (`docs/run-log-2026-10.md`, 30 Oct) has the commands and output. On `4f9bed6`
unless noted (the abort proofs were rerun on `b3e13a0`, where a cleanup dir must be new), with a dummy job (`D:\reclaim-build\tmp\jobtest\dummy_job.py`) that prints a numbered
line every 2 s and, for the abort runs, writes partial output and starts a grandchild:

| proof | what was done | result |
|---|---|---|
| ancestry | `Win32_Process` parent chain of the runner | `pythonw.exe` -> `svchost.exe` (Task Scheduler) -> `services.exe`; no Claude Code process |
| 1b (pre-`4f9bed6`, same launch path) | launching shell stopped while the job waited on the RAM gate (free RAM 5.4-6.3 GB) | waited 10.5 min, then ran; 60/60 lines, `DUMMY DONE`, `END state=done rc=0` |
| 2 | launching shell stopped 5 s after the child started | ran on; 90/90 lines, `DUMMY DONE`, `END state=done rc=0`; `status` exit 0 |
| 3 (`b3e13a0`) | disk floor 1 GB under D:'s free space; the job creates its cleanup dir and writes 2 GB into it, and starts a grandchild | abort at 1,088 MB written; child, runner and grandchild gone; the job's `partial_*` dir removed, the cleanup dir left empty; D: back to its starting free space (1,345.57 GB) |
| 4b (`b3e13a0`) | as 3, with a junction to a canary folder inside the partial dir | the partial dir `REFUSED` and kept; the canary behind the junction intact; the tree ended |
| 5 (`b3e13a0`) | `launch` with a cleanup dir that already exists (holding an older file) | refused before any task was registered: `cleanup dir ... already exists`, exit 2; the older file untouched |

What is not proven on the machine: the RAM abort. Free RAM cannot be driven down on purpose
without harming other sessions, so that path is covered by `tests/test_detached_job.py` (a real
child process, faked RAM readings, the real kill and cleanup). Survival of a *real* reaper event
is BELIEVED, not observed: the reaper stops the process trees of a session's background shells,
the same as stopping the launching shell in proofs 1b and 2, and the ancestry shows no such
shell above the job. (A real reaper event in this session stopped a shell that was only
waiting on a job's log file; it could not have touched the job.)

The first proof run failed and is part of the record: the task then started the venv's
`pythonw.exe`, which launches a *console* `python.exe`, and the runner ended with `0xC000013A`
(a console control event) 10 s after its launching shell was stopped. The task now starts the
base interpreter's `pythonw.exe` (no console), and the command gets a hidden console of its own
in a new process group.
