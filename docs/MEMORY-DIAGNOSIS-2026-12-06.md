# Xod memory diagnosis — 2026-12-06

Written after an M1 Pro (16 GB) hit the macOS "Your system has run out of
application memory" dialog with Xod (paused) at **8.92 GB**. Xod was force-quit; the
Underkeel server (separate LaunchAgent, port 11435, phi4:mini) stayed healthy
throughout — the problem is inside the Electron app, not the engine.

## Measured

Failure state (photo of the screen, ~03:52 PT):

- Xod (paused) 8.92 GB in the Force Quit dialog; next largest app 0.80 GB.
- macOS asked on relaunch whether to "reopen its windows again" (crash restore).

Fresh instance, ~15 minutes after relaunch (measured over SSH):

| Process | Footprint |
| --- | --- |
| Renderer | 184 MB RSS (152 MB phys_footprint, peak 227 MB) |
| Main | 81 MB RSS (56 MB phys_footprint, peak 161 MB) |
| GPU helper | 72 MB |
| Bundled Python server | ~200 MB |
| Network + other helpers | ~55 MB |
| **Total** | **~0.59 GB** |

So the blow-up is session-driven growth (~15x over idle), not startup size.

Machine state after the incident: swap 7.3 of 8 GB used, load averages
5.7 / 8.9 / 15.0 — the machine had been thrashing.

Stored data is small, so history volume is not the driver: 295 sessions,
816 messages, 2.5 MB of message content in total (largest session: 2 messages,
1.9 MB — inline base64 images).

Electron profile on disk: Cache 320 MB + Code Cache 109 MB, unbounded and never
cleared by the app.

## What grows (code evidence)

1. **The page never reloads.** Closing the window hides it (background mode);
   the renderer, its DOM and ~20 polling timers (1.5-5 s cadences across the
   crew, desktop, media and activity panels) live for days.
2. **Chat DOM is never trimmed.** `selectSession()` renders every message of a
   chat; live turns append forever. Nothing caps `#chatMessages` children.
3. **Images are the multiplier.** Browser cockpit / mission cards poll every
   ~2 s and swap in fresh screenshot data URIs; messages embed screenshots,
   uploads and generated images as base64 data URIs. Each one is a JS string
   plus a decoded bitmap (~5 MB for a 1440x900 shot) in the renderer's image
   cache, which the app never bounds or clears.
4. **Built-app preview windows are uncapped** (`appWindows` in main.js): every
   "Launch it" opens another full Chromium window (~150-300 MB) that stays
   until manually closed.
5. **The shell had no memory watchdog at all:** nothing read
   `app.getAppMetrics()`, nothing cleared the session cache, no
   `disk-cache-size` bound.
6. **Restore:** the shell creates exactly one window at startup, but nothing
   audited windows after a crash restore.

## Fix (this branch, release claim 1.1.81)

- `electron/memory.js`: pure, tested shed policy (soft 1.5 GB, reset 2.5 GB,
  preview-window cap 3) in the style of `mode.js`.
- `electron/main.js`: a 60 s watchdog sums `app.getAppMetrics()`; soft shed =
  clear the session cache, ask the page to trim, close excess preview windows;
  hard shed (hidden window only) = destroy and recreate the renderer, which is
  safe because everything real lives in the server. Events are logged to
  `logs/memory.log` in the data dir so the next growth curve is attributable.
  Preview windows are LRU-capped at open time too; `disk-cache-size` is
  bounded at 256 MB; a startup audit closes any window this launch did not
  open (post-crash restore reopens the active chat only, never a window set).
- `app/static/js/app.js`: opening a chat renders only the newest 200 messages;
  "show earlier" pages older ones in from the fetched list; a trim keeps at
  most 300 message nodes in the DOM during live use (live-turn nodes are never
  trimmed); the shell's shed request trims harder (150).
- `electron/preload.js`: `xodDesktop.onMemoryShed`, same pattern as `onTalk`.
