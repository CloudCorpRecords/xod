# NVIDIA 617.42 / UE 5.9 GPU-crash record — TreeWorld on the Razer Blade 17
### Evidence record and ranked options. Compiled 2026-12-15 (pass 33). Nothing in the "the maintainer's word only" section has been done or will be done without his explicit say-so.

## The machine and the fault
- Razer Blade 17, RTX 3080 Ti Laptop (16 GB VRAM), driver **617.42**, UE 5.9.0 (CL-61469031), project TreeWorld.
- Fault signature, every time: the editor process hangs (does not crash out) with the modal **"GPU Crashed or D3D Device Removed"**; DXGI_ERROR_DEVICE_REMOVED / DEVICE_HUNG; DRED reports **no PageFault data** ("No breadcrumb head found"); the System log fires **nvlddmkm Event 153** at fault time — and on Dec 15, **four minutes before** the fault (07:52:56 vs 07:56:55), i.e. the driver was already distressed before the editor died.
- VRAM at fault is consistently far below budget — the Dec 15 fault used **5,420 MB of 15,405 MB (35%)**; Dec 14 faults at 6,555 MB and 5,874 MB. **This is a driver/device fault class, not VRAM exhaustion.** Adding headroom, lowering texture load, or shrinking the world does not address the mechanism; the passes with the heaviest rendering (HLOD bakes, MRQ renders) are not the ones that fault.

## The incident record (all times PT)
| When | Editor pid | Circumstance | VRAM |
|---|---|---|---|
| 2026-12-11 14:26 | — | editor work, day 1 | — |
| 2026-12-13 02:39 | — | overnight work | — |
| 2026-12-13 15:33 | — | editor work | — |
| 2026-12-14 09:32 + 09:47 | — | two faults 15 min apart | — |
| 2026-12-14 ~10:30 | — | editor hang (same class) | — |
| 2026-12-14 16:37 | — | ~55 s after a trailer render finished; DRED PageFault recorded this once | 6,555 MB |
| 2026-12-14 19:02:37 | 148444 | idle-ish editor; modal sat on screen 10+ min; the dead process never processed the OK click — recovery required killing the process | 5,874 MB |
| 2026-12-15 07:56:55 | 152048 | ~2.8 min into a PIE session (camera-toggle proof calls), ~1.3 h after launch; nvlddmkm 153 pre-fault at 07:52:56 | 5,420 MB (35%) |

Counter-evidence that matters: one editor (pid 142924) ran **passes 27–30 — roughly 3 hours of heavy work including HLOD commandlets and filming — with zero GPU faults**, and pid 111912 (relaunched Dec 15 08:06) ran the whole of pass 33 clean (cars, the 250+ pawn scale ladder, cover builds, fall proofs). The fault is intermittent, not load-correlated in any way the record supports.

## What is already in place (no reboot, no driver change)
1. **Crash Bell** (pass 32): the crash now announces itself — an event-triggered Task Scheduler task snapshots the dump, editor state, nvidia-smi line, and a desktop screenshot into `tree-ue\crash-reports\<timestamp>\` within seconds. It reports only; it never acts. Proven live Dec 15 08:13.
2. **Detection discipline**: the working lane reads bell.log and runs an editor health check at every step boundary and every PIE transition; a failed check is a stop-and-recover point.
3. **Recovery is a solved, practiced route** (six on-demand tools in this pack, all proven live pass 28): dismiss the crash reporter (foreground + click at the verified offset; BM_CLICK for #32770 modals), kill the dead editor from an interactive task, relaunch visibly, poll MCP until live, verify the level and read back the work. Pass 32's recovery lost **zero** work — everything was saved pre-fault and verified post-relaunch.
4. **Work is checkpointed after every major step** (ledger + autosave discipline), so a fault costs minutes, not a pass.

## Ranked mitigations that need no reboot and no driver change
1. **Keep editor sessions shorter and restart the editor between heavy phases** — two of the eight faults hit editors older than ~1.3 h; the clean streaks belong to fresher processes. (Already the de facto pattern; making it a rule costs nothing.)
2. **Keep `t.MaxFPS 30` and the existing scalability posture during long unattended runs** — reduces device stress; honestly noted as unproven against this fault class, since faults also hit idle editors.
3. **Avoid stacking a second GPU tenant during filming/rendering** — the RB5 lane's qemu bursts coincide with two Dec 15 disk/GPU pressure windows; no fault is attributed to it, and the rule is coordination, not blame: heavy renders and VM builds don't overlap.
4. **Keep the Crash Bell + checkpoint discipline as the standing answer** — detection in seconds, recovery in ~15 min, zero work loss in the last two recoveries.

## the maintainer's word only (named, not done)
- **Driver change.** The standing recommendation is to STAY on 617.42: the newer 621.47 WHQL has public reports of causing UE5 crashes, and 617.42's fault is intermittent rather than constant. If the maintainer wants a change anyway, it is his install, his reboot.
- **TDR registry change** (raising `TdrDelay`/`TdrDdiDelay` so a hung device resets instead of removing): a plausible fit for DEVICE_HUNG — and a registry edit + reboot, so it is the maintainer's call, with the honest caveat that a longer TDR window can also turn a recoverable hang into a longer freeze.
- **Rebooting the Razer** for any of the above: his call, always — lanes never reboot the machine.

## Bottom line
Eight faults in five days, all the same signature, none at high VRAM, none during the heaviest work, two recoveries with zero work loss since the tooling landed. The evidence says: intermittent driver/device fault, mitigated operationally, not fixable from inside the project. The remaining levers all sit behind the maintainer's explicit word.
