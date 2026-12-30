# ADR-0052: Always-on tray app (logic and a runnable tray, placeholder icons)

Status: accepted for this scope (roadmap 2a, `docs/specs/product-roadmap.md` §4). Scope: the tray's
logic and a runnable tray with placeholder icons. **Logon registration and uninstaller removal are
a follow-up** (below).

## Context

The goal of roadmap phase 2 is that the user never thinks about disk space. 2a asks for an
always-on tray icon whose colour shows the C: state, a tooltip with free space and the forecast, and
a menu (one-click clean, open dashboard, last weekly-clean result, pause auto-clean, quit). Budget:
under 50 MB RAM and ~0% CPU idle (restated on private memory, decision 9). It must never scan; it
reads what the scheduled tasks produce.

Facts found in the code before deciding (all on `main`, 20 Dec 2026):

- State the tray can read without scanning: `shutil.disk_usage`; `data/growth.sqlite3` (the
  growth-snapshot task, every 4 h); `data/autoclean_state.json` (the weekly task: last full run and
  the tools still in use; it records **no freed-bytes figure**); `config.toml` (`[autoclean]
  enabled`, `[notifications] disk_threshold_percent`).
- There is **no forecast** yet (2b). The tooltip therefore carries free space and recent growth.
- Importing `reclaim.cli`, `reclaim.config` (pydantic) or `reclaim.growth` pulls in the scanner,
  the index and the pydantic models. That alone would put an always-on process over its RAM budget
  and would break "the tray never scans".
- One-click clean has no non-UI entry point: the dashboard builds a preview, the user confirms,
  then it goes through `apply_batch`. `reclaim auto-clean --apply` exists but has no confirmation
  and is the scheduled task's command.
- The weekly task re-reads `[autoclean] enabled` on every run (`--scheduled`), so a stale task does
  nothing while the flag is false (ADR-0034). That is the existing pause mechanism.
- Nothing in `pyproject.toml` provides a tray. `pywin32` is only a transitive dependency of `mcp`,
  `Pillow` is only in the optional `[ai]` extra, `pystray` is absent.

## Decision

1. **ctypes, no new dependency** (`Shell_NotifyIconW`, a hidden message-only window, a `WM_TIMER`,
   `TrackPopupMenuEx`), in the style of `relocate.py` and `packaging/detached_job.py`. Reasons:
   `pystray` would be a new dependency, `Pillow` is optional and heavy, `pywin32` is only
   transitive (relying on a transitive dependency is fragile and adds a bundled DLL set), and the
   whole job is about 300 lines.
2. **Logic is separate from drawing.**
   - `tray_state.py`: pure functions of the inputs: icon state, tooltip text, menu model. No I/O,
     no clock, no product name (passed in).
   - `tray_sources.py`: read-only readers for the four sources above. Each returns None on a
     missing, corrupt or foreign file and never raises; the view then says "unknown".
     `growth.sqlite3` is opened `mode=ro` with its own small query (not through `growth.py`, which
     imports the scanner); the app's pydantic Config is not imported.
   - `tray.py`: the controller (refresh, menu dispatch, error containment) and the entry point.
   - `tray_win32.py`: the thin ctypes UI. `tray_icons.py`: runtime-generated placeholder icons.
   - Tests inject a fake UI. No test creates a real icon, and a subprocess test pins that importing
     the tray never loads the scanner, executor, purge/regenerable code, the growth module, pydantic
     or `reclaim.cli`.
3. **Icon state** from percent used on the system drive: `ok` below the alert threshold, `warn` from
   it (`[notifications] disk_threshold_percent`, default 80, so the icon turns amber exactly when the
   existing alert fires), `critical` from 90 (or 5 points above a higher custom threshold, capped
   at 100), `unknown` (grey ring) when the disk cannot be read. Shape differs per state as well as
   colour (disc, diamond, square, ring).
4. **Tooltip**: `<product>: C: 78% used, 216.0 GB free`, then `Recent growth: +3.0 GB over 6 days`
   (net change of the volume's used bytes over the stored snapshots in the last 7 days; needs at
   least a day of history and a newest snapshot under 12 h old, else "not enough data yet"), and
   "Auto-clean is off" when it is. **No days-to-full number is ever invented**: the forecast is not
   shown by default (2b's eval decides that), and `TrayInputs.forecast_text` is the single seam to
   pass it through later. At most 127 characters (the Windows limit).
5. **Menu** and what each item calls:
   - *One-click clean...* and *Open dashboard*: the same action, the existing launcher (`reclaim.exe
     dashboard`, same command and working directory as the Start Menu shortcut; from source
     `python -m reclaim.cli dashboard`), or just the browser when a dashboard already answers on
     127.0.0.1:8420. **One-click clean is redirected to the dashboard**, because its preview and
     confirmation live there and there is no safe non-UI entry point. The dashboard has no URL
     route to its one-click page, so the tray cannot deep-link to it. The tray deletes nothing.
   - *Last weekly clean: N days ago (K tools still in use)*: informational, disabled. It shows the
     date of the last full run from `autoclean_state.json`. A freed-bytes figure does not exist in
     any state file; adding one would be a change to the weekly task and is left out.
   - *Pause auto-clean*: `config.set_autoclean_enabled(path, enabled=False)`, the existing writer
     behind the Settings toggle, imported only when clicked. No `schtasks` change: the task stays
     registered and does nothing while the flag is off (ADR-0034). When the flag is already off (or
     the config is unreadable) the item is shown **disabled**, with the text "turn it on in
     Settings". There is no tray-side "resume": "off" and "never opted in" are the same flag, so
     resuming from the tray could switch on something the user never chose.
   - *Quit*.
6. **Refresh without polling**: one `WM_TIMER` every 5 minutes, plus a refresh just before the menu
   opens. Between events the process sleeps in `GetMessageW`: no thread, no loop, no file watcher.
   The sources change every few hours at most, so a finer cadence buys nothing.
7. **Names**: every user-visible string takes the product name from one constant,
   `reclaim.tray.PRODUCT_NAME`, with a TODO to replace it with `branding.PRODUCT_NAME` once PR #289
   is on main. The window class (`DiskSpaceTrayWindow`) and the single-instance mutex
   (`Local\DiskSpaceTraySingleton`) are product-neutral.
8. **Entry point**: `python -m reclaim.tray`, and `packaging/entry_point.py` dispatches
   `reclaim.exe tray` to it **before** importing `reclaim.cli`, for the import-weight reason above.
9. **Budget is measured, not assumed**: `scripts/measure_tray_budget.py` starts the tray, samples
   working set, private bytes and CPU for 60 s idle and exits non-zero outside < 25 MB of private
   bytes and < 0.5% of a core. Its results go in the PR description, not here.
   **Restated 29 Dec 2026** (it was < 50 MB of working set). The installed tray (build 19) was
   sampled every minute for 8.5 hours, up to 16.9 hours after its start, 510 samples:

   | | first hour | last hour | range | change per hour (95% interval) |
   |---|---|---|---|---|
   | private bytes, MB | 19.58 | 19.38 | 18.87 to 19.79 | -0.018 (-0.043 to +0.007) |
   | working set, MB | 67.92 | 66.22 | 65.53 to 75.20 | -0.119 (-0.331 to +0.093) |
   | of which program files, MB | 62.06 | 62.07 | 62.05 to 62.07 | +0.002 (+0.001 to +0.003) |
   | handles | 188 | 188 | 188 | 0 |

   Private bytes, together with the handle count, are the leak signal: they are what the tray
   itself asked for. Neither grew. The other 62 MB is program files read into memory: 49 MB of
   it is `reclaim.exe` itself, the rest is libraries. Windows can drop those pages without
   saving them when another program needs the room, but until then they do occupy memory, so
   the tray's full cost on an idle PC is about 66 MB, not 20. How much of the 62 MB other
   programs share could not be measured: the share count Windows reports was the same for a
   control file only one process had open.

## Consequences

- **Follow-up (out of scope here, goes with the rename migration):**
  - register the tray at logon, per user, no admin (installer; no `.iss` change in this PR);
  - remove it in the uninstaller, including ending a running tray process;
  - a windowless launch: `reclaim.exe tray` is a console build and would show a console window;
  - final icons (this PR draws plain shapes: no logo, no brand art);
  - show the 2b forecast through `forecast_text` once its eval allows it by default.
- The packaged build's RAM can differ from a source run's. The script takes `--exe` to measure the
  installed exe once it has the `tray` argument; until then the source figure is a stand-in.
- Growth text is "recent growth", not a trend: with fewer than two snapshots a day apart, or a
  snapshot task that stopped, the tooltip says "not enough data yet".
- The dashboard URL is 127.0.0.1:8420. A dashboard started on another port is not detected, and
  the tray would start a second one.
- Pausing from the tray also removes the toggle's on-state in Settings; the user turns it back on
  there. A tray that quietly switched it on again would break the opt-in rule of ADR-0034.
- The Win32 layer is exercised only by running it (the budget script and the PR screenshot), not by
  the unit tests, which inject a fake UI by design.

## Alternatives

- **`pystray` + `Pillow`**: less code, but two new dependencies (one of them optional and heavy
  today), a thread per icon and more RAM. Rejected: "do not add dependencies" and the RAM budget.
- **`pywin32` (`win32gui`)**: already in `uv.lock`, but only as a transitive dependency of `mcp`;
  it would couple the tray to that and add a DLL set to the bundle for a few hundred lines of ctypes.
- **Tray inside the dashboard server**: no second process, but the server's imports (FastAPI,
  scanner, pydantic) are the weight the budget excludes, and the tray must outlive the dashboard.
- **One-click clean straight from the tray** (`auto-clean --apply` or `regenerable` directly):
  a new deletion path with no preview or confirmation. Rejected; the safety review of every
  deletion path is the dashboard's.
- **Pause by `schtasks /change /disable`**: a new scheduled-task mutation path beside ADR-0034's
  registration code, and it could disagree with the config flag. Rejected in favour of the flag the
  scheduled run already re-reads.
- **File-change notification** (`ReadDirectoryChangesW`) instead of a timer: instant updates, but a
  handle and a wait loop for state that changes every few hours.

## Addendum (26 Dec 2026, second review)

- **The window is a hidden top-level window, not a message-only one.** Explorer announces a new taskbar
  with a broadcast, which message-only windows never receive, so the icon was gone for good after an
  Explorer restart. Checked with a real window and a real broadcast on a private desktop.
- **A refused icon is tried again every 10 seconds**, and the 5-minute timer puts back an icon that
  disappeared. At sign-in this process can start before the taskbar exists.
- **No double-click action.** Its first click already opens the menu; the second then closed the menu or
  started a second dashboard. A dashboard that is still starting is not started twice.
- **A failed menu action shows a notification.** "Pause auto-clean" that failed left no trace.
- "Today" and "yesterday" follow the user's calendar, the percentage is rounded down so it never
  contradicts the icon, and an unreadable record reads "unknown" instead of "none recorded yet".
- The Win32 layer now has tests, driven through its window procedure with stand-ins. `run` refuses under
  pytest.

## Addendum (27 Dec 2026): starts at sign-in

- The installer adds a per-user `Run` entry (`reclaim.exe tray`). It opens no window, because the exe is
  built with `--windows-console-mode=attach`. The user can switch it off under Settings > Apps > Startup.
- A first install does not start the tray; the next sign-in does.
- An upgrade asks a running tray to close through its own window, then starts the new one.
- The uninstaller already ended every `reclaim.exe` before removing files; it now removes the entry too.
