# ADR-0054: Exclusions fail closed: nothing walks the disk without a loaded list

Date: 2026-12-26. Status: accepted.

## Context

Four times, a tool touched folders the owner had excluded. The fourth, on 26 Dec 2026, was a timing
script that called the weekly clean's own functions directly. They took `excluded_patterns=()` as a
silent default, so the run could read sizes and dates in excluded folders. Nothing was deleted.

The common cause is that an empty exclusion list looked the same as "this user has no exclusions":

- `load_config` returned empty defaults when `config.toml` was missing.
- Twelve library functions accepted an empty list, or took no list at all.
- The operator tools `packaging/detached_job.py` (which can delete) and `scripts/relocate_dir.ps1`
  (which moves folders) had no exclusion check.
- `index-prune` checked every indexed folder on disk, excluded ones included.

## Decision

1. **An empty list always means "not loaded".** The shipped `config.toml` starts with
   `project_names = [".ssh", ".gnupg"]`, so a healthy install never has an empty one. Patterns that
   name nothing (`""`, `*`) count as empty.
2. **One gate for every command.** `cli.main` refuses to run any command except `mode` when the list
   is empty or the file is missing. The tray applies the same rule with a stdlib-only read. The
   message says what to add to which file. Scheduled runs also leave a failed-run record.
3. **The library refuses too.** Functions that are handed a list call `require_exclusions` before
   their first filesystem call. Low-level helpers that are handed only a folder call
   `require_loaded`, which passes once a non-empty list has been accepted in the process. This is
   what stops a script that skips the CLI.
   `RegenerableEnv.from_os_environment` now takes the list as a required argument.
4. **Operator tools** (`scripts/`, `packaging/`, `evals/`) call `require_ready(*sys.argv[1:])` first.
   It refuses an empty hard-exclusion list, and any argument or working directory that names an
   excluded project. PowerShell tools use `scripts/exclusion_guard.ps1`. `detached_job.py` is deployed
   as one file, so it carries a copy of the list; a test keeps the three copies equal.
5. **One explicit exception:** `RECLAIM_HERMETIC_TEST=1`, set by the repo-root `conftest.py`, and
   honoured only under pytest.
6. **The tests enumerate.** `tests/test_exclusions_fail_closed.py` finds every command from the
   argument parser, every product function that lists a folder and every runnable tool from the source,
   and fails for one that lacks the guard. It also runs each tool against an emptied list.

7. **Tests cannot reach the real drives.** `drives.list_fixed_drives` refuses under pytest. A fifth slip
   happened while this was being reviewed: a reviewer removed a guard to see whether its test would
   notice, and that test then sampled the real drives with no list. A test of a guard now has to stay
   harmless when the guard is gone.

`index-prune` now keeps rows in excluded folders without checking those folders.

## Consequences

- `recover` and `undo` refuse as well. If `config.toml` is lost, kept copies stay safe in the vault, but
  getting them back needs one line added to the file first. The refusal text shows that line.
- An install that was upgraded from a version whose shipped config had no list refuses to run until one
  name is added. The installer never overwrites a user's `config.toml`.
- The guard proves that *a* list was loaded, not that it is the *right* one. A config that still has
  `.ssh` but has lost a project name passes.
- `require_loaded` is process-wide: once one list is accepted, a later call to a low-level helper with
  no list passes. Every function that can be handed a list still checks its own.
- A full scan still records names and sizes inside excluded folders in the index (it never opens files
  or runs git there). The growth report's "Excluded projects" total depends on that. Unchanged here.

## Alternatives

- **Guard only the commands.** Rejected: the script that caused this never went through a command.
- **Built-in patterns merged into every list.** Rejected: the list would never be empty, so a failed
  load would become undetectable.
- **Treat "not configured" and "configured empty" differently.** Rejected: a truncated file looks like
  the first and must be refused.
