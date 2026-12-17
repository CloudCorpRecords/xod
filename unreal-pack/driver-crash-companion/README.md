# Driver Crash Companion — UE editor GPU crashes on NVIDIA 617.42

**This is not a tool and not a fix.** It is a diagnostics companion for a
specific, measured crash family: Unreal Editor 5.9 dying under GPU load on
NVIDIA driver **617.42** (RTX 3080 Ti Laptop). It ships in its own folder,
separate from the pack's tool code, because a driver fault is not a feature —
anyone hitting editor GPU crashes can use this without adopting the pack.

Contents:

- [DIAGNOSTICS.md](DIAGNOSTICS.md) — symptom signatures and the evidence log:
  how to tell this crash family from a project defect, a thermal shutdown, or
  VRAM exhaustion (it was none of those three).
- [MITIGATION-CHECKLIST.md](MITIGATION-CHECKLIST.md) — what actually reduces
  recurrence: stay on 617.42, chunk heavy work, cap the idle viewport, watch
  the temperature band. Each item labeled proven vs untested.
- [CRASH-BELL.md](CRASH-BELL.md) — TreeCrashBell: an event-triggered
  evidence snapshot (Task Scheduler on nvlddmkm Event 153), the detection
  mechanism that is NOT a watchdog — it only rings. Ships with
  `crash-bell.ps1` + `TreeCrashBell.xml` so it is rebuildable on a new
  machine (registry L93).
- [RECOVERY-RUNBOOK.md](RECOVERY-RUNBOOK.md) — the recovery route that works
  when the editor dies: modal dismissal, relaunch route, and the closing
  rule — *a recovery is not done until the crash reporter is dismissed AND
  the desktop is screenshot-verified clean.*

Standing verdict, up front: **no fix exists for this crash family and none
was ever applied.** The newest driver at record time (621.47 WHQL) is
reported to cause black screens/crashes in UE5 titles; 617.42 is the
community's stable fallback. The recommendation is to stay on 617.42 and
mitigate. If that changes, it changes here first, with evidence.
