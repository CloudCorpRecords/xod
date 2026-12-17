# Mitigation checklist — reducing recurrence (not a fix)

Nothing here fixes the 617.42 fault. These are the measures that measurably
reduced exposure on the proving ground, labeled honestly.

## Driver

- [ ] **Stay on 617.42** for UE5 work. Do not install the 621 branch as a
      remedy (see DIAGNOSTICS.md — it is reported worse for UE5).
- [ ] Make no TDR registry changes as a first resort. On the proving ground
      TdrDelay/TdrDdiDelay/TdrLevel were never touched; a TdrDelay bump is a
      human-approved experiment, not a default.

## Heat — the controllable variable

- [ ] **Cap the idle editor.** A maximized realtime viewport idles the GPU
      at ~88 °C / 97–98% util doing nothing. Console command `t.MaxFPS 30`
      brought it to ~81 °C / 40% within a minute. The cap is **per-session**:
      re-send it after every editor restart. *(Proven.)*
- [ ] Treat sustained **>85 °C / long 99% util** as crash territory;
      **88 °C = pause**. Chunk heavy work (renders, captures, PIE bursts)
      instead of running it in one sustained block. *(Proven pattern across
      all recorded events.)*
- [ ] For heavy renders, consider spatial AA ×2 and/or render pauses.
      *(Untested mitigation — the identical render both completed and
      faulted on different attempts, so no setting is proven safe.)*

## Work discipline

- [ ] **Save before every heavy operation.** Every recorded crash cost zero
      work because the level was saved minutes before. This is the whole
      ballgame: the fault is intermittent, the saves are not.
- [ ] Save before any hard editor kill, too — the recovery route dismisses
      the Restore Packages modal, which is only safe because the level was
      saved first.
- [ ] Before reinstalling a rebuilt plugin DLL, kill any lingering
      `CrashReportClientEditor` process — it can hold the old DLL open and
      wedge file copies in a retry loop. *(Proven, Pass 9.)*

## If it recurs

- [ ] Capture the exact workload + shader + temperature at the fault before
      changing anything (the evidence log in DIAGNOSTICS.md is the format).
- [ ] Then follow RECOVERY-RUNBOOK.md — and finish it: reporter dismissed,
      desktop screenshot-verified clean.
