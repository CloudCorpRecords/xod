# TreeCrashBell — a bell, not a watchdog

**The distinction (the maintainer, 2026-12-15):** a watchdog is a resident process that
polls, decides, and acts — it costs memory forever and takes the user's
machine into its own hands. A bell does none of that. It is a Windows Task
Scheduler task whose trigger is the crash event itself. Between crashes,
nothing of ours runs at all — no process, no timer, no polling loop; the
evaluator is the Windows Event Log / Task Scheduler service the OS already
runs. When the driver faults, the bell rings once: it snapshots the evidence
and exits. Deciding what to do stays with the agent, at its next step
boundary.

Registry: **L93** (canonical evidence + proof).

## What it does when it rings

One hidden run of `crash-bell.ps1`
(`powershell.exe -WindowStyle Hidden -NoProfile -ExecutionPolicy Bypass`):

- creates `$HOME\tree-ue\crash-reports\<yyyyMMdd-HHmmss>\`
- writes `report.txt`: timestamp, last `nvlddmkm` Event 153 time, last
  UnrealEditor Application Error 1000 time, newest `*.nv-gpudmp` under the
  project's `Saved\Logs`, newest folder under `Saved\Crashes`, UnrealEditor
  and CrashReportClientEditor process state, one `nvidia-smi` line, and the
  screenshot result
- saves `desktop.png`: the full virtual-screen desktop, exactly as the user
  would see it (the task runs as the interactive user, not session 0)
- appends ONE line to `crash-reports\bell.log`:
  `<stamp>  dump=<name>  editor=<state>  report=<folder>`

It never clicks, never kills, never relaunches, never shows a window.

## Triggers (verified against the proving ground's real logs)

1. **System log, provider `nvlddmkm`, Event ID 153.** This is the event that
   actually fires when driver 617.42 faults (2026-12-15: 07:52:56, 07:56:55,
   07:57:01 PT around one GPU crash).
2. **Application log, provider `Application Error`, Event ID 1000,
   XPath-filtered to `EventData[Data[1]='UnrealEditor.exe']`.** The provider
   exists on the machine, but it did NOT fire for the 2026-12-15 GPU crash —
   a device-hang wedges the editor instead of faulting the process (that
   window's 1000 events were another app entirely, and Windows Error
   Reporting logged nothing). Registered, filtered, for true process-fault
   crashes only — so unrelated app crashes never ring it.

Task settings that matter: principal = the interactive user
(`InteractiveToken`, so the screenshot sees the real desktop), `Hidden=true`,
`MultipleInstancesPolicy=IgnoreNew` (a fault cluster can't stack snapshots).

## Rebuild on a new machine

```powershell
# 1. Place the script
Copy-Item crash-bell.ps1 $HOME\tree-ue\crash-bell.ps1
New-Item -ItemType Directory -Force $HOME\tree-ue\crash-reports

# 2. Register the task from the shipped XML (edit paths/user if needed)
$xml = Get-Content .\TreeCrashBell.xml -Raw
$account = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$xml = $xml.Replace('ACCOUNT_PLACEHOLDER', [Security.SecurityElement]::Escape($account))
Register-ScheduledTask -Xml $xml -TaskName TreeCrashBell -Force

# 3. Proof WITHOUT faking a GPU crash: temporarily add a third EventTrigger
#    on a custom source, fire it, verify, remove it, re-export and read back.
eventcreate /ID 999 /L APPLICATION /T INFORMATION /SO TreeCrashBellTest /D "bell proof"
# -> expect a crash-reports\<timestamp>\ folder, a real desktop.png,
#    and one new bell.log line within seconds; LastTaskResult 0.
```

The proving-ground proof (Pass 32, 2026-12-15 08:13 PT) is recorded in
registry L93: the test fire produced a looked-at screenshot of the real
desktop and a bell.log line naming that morning's actual GPU dump; the
exported final XML was read back showing only the two real triggers.

## Lane discipline that pairs with it

The bell only rings; the lane still has to listen. Standing rules on the
proving ground: read `bell.log` at every step boundary, and run the
`editor_state` health check at every harness PIE transition and every step
boundary — a failed health check is a stop-and-recover point, not a line to
log and walk past. Recovery itself stays the on-demand runbook
([RECOVERY-RUNBOOK.md](RECOVERY-RUNBOOK.md)), executed by the agent.
