# Row 13 for build 17: isolated-profile install as `ReclaimSmokeTest` (about 45 min)

This is the closest this PC gets to a clean machine (Windows Home has no Sandbox or Hyper-V).
`ReclaimSmokeTest` is a local non-admin account. Its profile still holds Reclaim state from August, so step B removes that first.

What changed since the build 14 version of these steps:
- The installer is build 17.
- The task-limit defect (#248) is fixed in this build.
- The installer now registers three tasks, not two. Growth Snapshot is the new one.

## A. Prepare (as yourself). Already done, 20 Dec.

Both installers are in a folder every account can read:

| Installer | Size | SHA-256 |
|---|---|---|
| `C:\Users\Public\Downloads\reclaim-setup-1.4.0-1aa2e51.exe` (build 17, main `1aa2e51`) | 307,586,724 B | `C96FC8E404AB865D95ED8950FFCC817B05DE1205BE6AA7F64DFE3C608B583F70` |
| `C:\Users\Public\Downloads\reclaim-setup-1.3.0.exe` (the v1.3.0 GitHub release) | 19,213,470 B | `7F02AB7B488E51212E7BDE0E686C742B448D90073DF103DA9CE2885F6460D7C3` |

Check both in PowerShell before running either:

```powershell
Get-FileHash C:\Users\Public\Downloads\reclaim-setup-*.exe -Algorithm SHA256
```

## B. Sign in as `ReclaimSmokeTest`, then reset its old Reclaim state, in this order

To sign in: Win+L, then Other user.

1. Close any Reclaim window or tray item. In Task Manager → Details, end any `reclaim.exe` owned by ReclaimSmokeTest.
2. Uninstall the old build: Settings → Apps → Installed apps → **Reclaim** → Uninstall.
   - When it asks "Also delete this data folder now?", choose **Yes**. It is a test account, with nothing to keep.
   - If Reclaim is not listed, skip to step 3.
3. Open **PowerShell** (not as admin). Run this check and read what it prints:
   ```powershell
   Test-Path "$env:LOCALAPPDATA\Programs\Reclaim"
   Get-ScheduledTask | Where-Object { $_.TaskName -like '*(ReclaimSmokeTest)' -or $_.TaskName -eq 'Reclaim Disk Space Check' } | Select-Object TaskName, State
   Test-Path 'HKCU:\Software\Classes\reclaim-notify'
   Test-Path 'HKCU:\Software\Classes\AppUserModelId\Reclaim.DiskCleanup'
   Get-ChildItem "$env:APPDATA\Microsoft\Windows\Start Menu\Programs" -Filter 'Reclaim*' -ErrorAction SilentlyContinue
   ```
4. Then, as a **separate** step, remove only what step 3 showed:
   - **The folder:**
     ```powershell
     Remove-Item -LiteralPath "$env:LOCALAPPDATA\Programs\Reclaim" -Recurse -Force
     ```
   - **Each task, by its exact name from step 3:**
     ```powershell
     Unregister-ScheduledTask -TaskName '<name from step 3>' -Confirm:$false
     ```
     The usual names are:
     - `Reclaim Disk Space Check (ReclaimSmokeTest)`
     - `Reclaim Growth Snapshot (ReclaimSmokeTest)`
     - `Reclaim Weekly Auto-Clean (ReclaimSmokeTest)`
     - the old `Reclaim Disk Space Check`

     **Never** remove a task ending in `(gaura)`, or one starting `ReclaimJob-` or `ReclaimAutoResume`. Those are yours.
   - **The registry keys:**
     ```powershell
     Remove-Item 'HKCU:\Software\Classes\reclaim-notify' -Recurse
     Remove-Item 'HKCU:\Software\Classes\AppUserModelId\Reclaim.DiskCleanup' -Recurse
     ```
   - **The Start menu entry:**
     ```powershell
     Remove-Item -LiteralPath "<path from step 3>" -Recurse
     ```
5. Run step 3 again. Every line should print `False` or nothing. That is the clean starting point.

Keep the account itself. It is the only one on this PC with the 8.3 short-name TEMP path. That path is what frozen check 1e needs, and that check was BLOCKED on your own account.

## C. Upgrade path first (checklist: "the upgrade from 1.3.0")

1. Run `reclaim-setup-1.3.0.exe`. Note whether a UAC prompt appears; it should not.
2. Open Reclaim once, then close it.
3. Run `reclaim-setup-1.4.0-1aa2e51.exe` over it. Expect:
   - no UAC prompt;
   - `& "$env:LOCALAPPDATA\Programs\Reclaim\reclaim.exe" --version` prints `reclaim 1.4.0`;
   - your 1.3.0 settings are kept.
4. Check the hash of the installed exe (build 17):
   ```powershell
   (Get-FileHash "$env:LOCALAPPDATA\Programs\Reclaim\reclaim.exe" -Algorithm SHA256).Hash
   ```
   It should print `69A09F4334FC0608A8FDF3152C60252B280D28FA8A3503AA7A6FD5DB31905B47`.

## D. First run and the 1.4.0 checks (tick each one)

- [ ] The first-run overlay shows on the first open. The header shows Safe mode.
- [ ] Switch to Advanced: seven tabs.
- [ ] Agent Leftovers is off in safe mode; its category is not offered.
- [ ] Move to Another Drive works on a throwaway folder:
  1. Create `C:\Users\ReclaimSmokeTest\Documents\movetest` with a few files.
  2. Move it to `D:`.
  3. Open it through the junction.
  4. Roll it back.
- [ ] Settings shows the assistant setup text, and it can be copied.
- [ ] Right after the install, these tasks exist:
  - `Reclaim Growth Snapshot (ReclaimSmokeTest)`
  - only if low disk space alerts are on (off on a first install), `Reclaim Disk Space Check (ReclaimSmokeTest)`
  - and, only if the weekly clean is on, `Reclaim Weekly Auto-Clean (ReclaimSmokeTest)`

  List them with:
  ```powershell
  Get-ScheduledTask | Where-Object { $_.TaskName -like 'Reclaim*(ReclaimSmokeTest)' } | Select-Object TaskName, State
  ```
- [ ] Settings → **Low disk space alert** on: a `Reclaim Disk Space Check (ReclaimSmokeTest)` task appears, and `config.toml` shows `[notifications] enabled = true`. Off: the task is removed, and it shows `false`. Turn it on again.
- [ ] Disable the disk task in Task Scheduler and run the installer again: it is still disabled.
- [ ] Settings → **Weekly cache clean** ("Clean my regenerable caches weekly") on: a `Reclaim Weekly Auto-Clean (ReclaimSmokeTest)` task appears. Off: it is removed.
- [ ] Settings → **Disk growth alert** shows **Off** by default, with the limits text. Turn it on, then off: `config.toml` gains `[growth] alert_enabled = true`, then `false`.
- [ ] Task Scheduler → right-click `Reclaim Disk Space Check (ReclaimSmokeTest)` → Run. After about 10 s, Last Run Result is `The operation completed successfully. (0x0)`. This is the #248 fix.
- [ ] Overview:
  1. Run a scan.
  2. Apply one small Recycle Bin item (safe mode).
  3. **Undo/restore** it.

  The file is back.
- [ ] "What changed" (Advanced) and the one-line summary (Simple) show either data or "Not enough snapshots yet" (Simple: "Disk growth: not enough snapshots yet."). Not an error.

## E. Uninstall

Settings → Apps → Reclaim → Uninstall, and answer **No** to "Also delete this data folder now?" (the default). Expect:
- `%LOCALAPPDATA%\Programs\Reclaim\data` and `config.toml` remain;
- all the account's Reclaim tasks are gone (step B3's `Get-ScheduledTask` line shows nothing);
- the `reclaim-notify` key is gone.

## F. Finish

Sign out and go back to your account. Send me the ticks and anything that looked wrong; a screenshot of anything odd helps. I'll fill in row 13 of the checklist.
