# ADR-0059: Excluded folders are managed in Settings and take effect at once

Status: accepted (1 Jan 2027). Builds on ADR-0039, ADR-0054 and ADR-0058.

## Context

A user could exclude a folder only by editing `config.toml`. That is the most important safety
setting, so the owner wants it in Settings before the beta. Two facts made a plain form unsafe:

- **The dashboard server keeps the configuration in memory.** Seen on build 22 (1 Jan 2027): the tray
  paused the weekly clean by writing `config.toml`, Settings went on showing "on", and the next click
  switched it the wrong way. An exclusion written by another process would be missed the same way.
- **A scan, a one-click clean or the weekly clean can be running** with the list it started with.

## Decision

1. **Where it is stored.** One entry per folder in `[safety] deny`, as the folder's full path with `/`
   and with `[` written as `[[]`. No new key: an older build, after a rollback, would ignore a key it
   does not know and the folder would silently lose its protection. Every reader of the list (scan,
   clean, apply, growth, index check, tray, assistant) already honours `deny`, including the contents,
   upper and lower case, a trailing slash, short names and where a junction leads.
2. **What may be added.** An existing folder on a local drive, written as a full path. Refused, with the
   reason: a file, a missing folder, a drive root, the Windows and Program Files folders, the user's
   profile folder itself and anything above it (they would exclude everything), a network path, text
   with `*`, `?` or control characters. The stored path is the folder as written; where that is really
   somewhere else, the answer shows the real place too. Adding one that is already covered changes
   nothing and says which entry covers it.
3. **What may be removed.** Only entries that name one plain folder. Names (`[exclusions]
   project_names`), patterns and `re:` entries are listed as "locked: set in config.toml" and have no
   Remove button; the server refuses them too. Removing needs a second step that names the folder and
   says that scans and cleans will look inside again. The last remaining entry cannot be removed (an
   empty list means "not loaded", ADR-0054). A folder that another entry still covers stays excluded,
   and the answer says so.
4. **At once, in this order:** write `config.toml` (to a file beside it, then replace, so that it is never
   half written); take the new list into use; cancel a running scan, duplicate check or AI analysis of
   this server; drop what was computed with the old list; turn the index rows inside the folder into its
   one row with the last known size and date (rows only, the folder is not opened). Only then does the
   request answer. If a step after the write fails, the exclusion stays and the answer says what is left
   to do; the rows are then collapsed before the next scan or candidate list, never shown.
5. **A change made by another process counts as well.** Before each request the server compares the
   file's time and size with what it loaded and reads it again when they differ. The assistant server
   does the same. A file that cannot be read keeps the list in memory and refuses every scan, clean and
   apply until it can be read.
6. **A clean that is running stops.** One-click and weekly clean look at the file before every
   removal and before each tool command. When an exclusion was added since the start, or the
   file can no longer be read, the clean stops there the way it stops at its time limit: what was
   removed stays counted, the rest is left for the next clean with the new list. Items moved to the
   vault or the Recycle Bin are checked one by one against the current list right before each move.
   A folder that is being moved to another drive is moved to the end: a move deletes nothing, and
   removing the old copy is a step of its own that checks the list as it is then.
7. **Removing an exclusion** never looks inside by itself: the one row stays until the next scan.

## Consequences

- An exclusion written by hand works without a restart.
- A tool's own clean (npm, pip, uv) that has already started is not interrupted; those tools empty only
  their own cache folders, and a cache that is or contains an excluded folder is not started (ADR-0039).
- The list in Settings shows names of the user's folders. They stay on the PC; the beta report and the
  diagnostics still hold none.

## Alternatives

- **A new `[exclusions] folders` key:** clearer in the file, but lost after a rollback.
- **A file of its own:** two places to read, and every reader has to know both.
- **Ask the user to restart:** leaves a window in which the folder is still scanned or cleaned.
