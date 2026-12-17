# Diagnostics — is this the 617.42 crash family?

## Symptom signatures (any two = strong match)

| Signature | Where you see it |
|---|---|
| **nvlddmkm Event ID 153** | Windows Event Viewer → System log, at the crash minute |
| D3D12 `Error_DMA_PageFault` faulting in a compute shader (e.g. `compute_02`) | Editor crash context / crash report |
| "GPU crash detected: Decoding Aftermath GPU Crash" + DRED reporting **"No PageFault data"** | Editor log (`<Project>/Saved/Logs/`) |
| Assertion in `D3D12Adapter.cpp:2067` | Crash Reporter dialog text |
| An `nv-gpudmp` GPU dump in the crash folder | `<Project>/Saved/Crashes/UECC-Windows-*/` |
| Editor process **survives** with a dead graphics device: window "Responding" per Windows, but the editor's API/MCP calls time out | Task Manager + any API probe |

## What it is NOT (each ruled out with evidence on the proving ground)

- **Not VRAM exhaustion.** Faults occurred at 4,111 / 7,492 / 5,786 MB of
  15,405 MB. If your fault is at ~full VRAM, you have a different problem.
- **Not a project defect.** The same signature hit landscape editing, an MRQ
  render, and a PIE start — unrelated workloads, one driver.
- **Not fixed by anything.** Verified 2026-12-12: no driver, RHI, editor, or
  registry change was ever made in response; TDR registry values
  (TdrDelay / TdrDdiDelay / TdrLevel) are unset (defaults); RHI remains
  DX12 SM6. Nothing can be credited with fixing it, and it recurs.

## Evidence log (proving ground: Razer Blade 17, RTX 3080 Ti Laptop GA103-A, driver 617.42 = 32.0.16.1742, 2026-09-29)

| When (PT) | Workload | Evidence |
|---|---|---|
| 2026-12-11 14:26:04/07 | Landscape work, pass 1 | nvlddmkm Event 153 ×2; D3D12 DMA page fault in compute shader `compute_02`; VRAM 4,111/15,405 MB. Zero data damage (level saved 4 min prior). |
| 2026-12-13 02:39:23 | MRQ render, 1920×1080, spatial AA ×4, frame 383/504 | nvlddmkm Event 153; Aftermath + DRED "No PageFault data"; VRAM 7,492/15,405 MB; GPU ~87 °C / 99% util sustained ~2.5 min. Editor survived, device dead, API timed out until restart. |
| 2026-12-13 10:57:22 | First NPC PIE proof run | LogD3D12RHI PageFault/DRED in editor log; VRAM 5,786/15,405 MB. Editor survived with a modal "Error" window blocking its API. |
| 2026-12-13 15:33 | First PIE start in a relaunched editor | D3D12 adapter assertion (D3D12Adapter.cpp:2067) + nv-gpudmp. No work lost (all saved). |

Pattern across events: **heavy sustained GPU compute on driver 617.42,
moderate VRAM, no page-fault data.** Intermittent, not deterministic — an
identical render completed cleanly on another attempt.

## Driver landscape at record time

- 617.42 (2026-09-29): the faulting driver — and still the recommendation.
- 621.47 WHQL (2026-12-01): multiple Dec 2026 reports describe it *causing*
  black screens/crashes in UE5 titles, with rollback to 617.42 as the stable
  fallback. Do not "fix" this family by upgrading into that branch.
