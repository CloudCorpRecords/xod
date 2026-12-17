# Recovery runbook — when the editor dies (or pretends not to)

For a human at the machine or an agent driving it remotely. Steps are in
order; each was proven on the proving ground, most of them more than once.

## 1. Diagnose before you touch anything

- The editor may be **brain-dead**: process alive, window "Responding", but
  its API/MCP calls time out (dead D3D device). Process-alive is not healthy.
- Check, in order: editor log tail (`<Project>/Saved/Logs/`), Windows System
  log for nvlddmkm Event 153 at the minute in question, newest folder in
  `<Project>/Saved/Crashes/`. Match against DIAGNOSTICS.md signatures.

## 2. Preserve state

- If the editor still answers calls, save now. If it doesn't, accept the last
  save as the state of the world — the mitigation discipline (save before
  heavy ops) is what makes this step boring.
- Note the workload at the fault for the evidence log.

## 3. Kill and relaunch

- Kill the editor process. Also kill any `CrashReportClientEditor` — it
  holds DLLs and dialogs open.
- Relaunch the editor **in the interactive desktop session**. A process
  spawned from a non-interactive context (e.g. a plain SSH session on
  Windows) lands in the wrong session and never appears. The proving ground
  uses a scheduled task in the interactive session whose action is a known
  launch script — check the task's script contents before running it
  (a leftover probe script once sat in ours).

## 4. Dismiss the modals that freeze the relaunch

- A **Restore Packages modal** can block the relaunched editor for minutes
  while Windows reports "Responding" — indistinguishable from a hang.
  Dismiss it by posting **WM_CLOSE** (0x0010) to the editor's window handle
  (find it by title via window enumeration; the title becomes
  "<Project> - Unreal Editor" once the modal clears). UIAutomation, Esc,
  and coordinate clicks all failed against this modal; WM_CLOSE worked
  first try, twice. Dismissing Restore is safe **only** because the level
  was saved before the kill (step 2).
- A modal **"Blueprint Asset Compilation Error"** dialog produces the same
  freeze and the same dismissal family.

## 5. Close the crash reporter — and prove the screen is clean

- Click **"Close Without Sending"** on the Crash Reporter (or kill the
  reporter process). 
- **THE RULE (learned the hard way, Pass 12):** a recovery is not done
  until the crash reporter is dismissed **AND the desktop is
  screenshot-verified clean**. On the proving ground a lane relaunched the
  editor, reported "healthy," and left the crash dialog sitting in the
  middle of the user's main display for hours. The process was healthy;
  the screen was not. Screenshot the desktop and LOOK at it.

## 6. Re-arm the session and verify before resuming

- Re-send per-session settings (console: `t.MaxFPS 30` — see
  MITIGATION-CHECKLIST.md).
- Verify at the destination: editor API/MCP answering, the level loaded,
  an actor census sane, viewport interaction proven (move the camera and
  read the new position back). Only then resume work.
