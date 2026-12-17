# Verification harness + filming

*Registry: H1, H2, H3, H4, E1, E2, G4. The project's discipline: a claim is
done only when read back at the destination. These routes make UI flows,
input, performance, and renders provable without a human at the keyboard.*

## UI proofs without a human click (H1)

In PIE: locate live widgets with the WidgetFinder toolset, act with the
WidgetExecutor toolset — `Click` returns Handled/Refused **with the reason**.
A Refused click is data: it exposed a real 0-width menu slot that screenshots
had hidden. Assert state changes numerically (widget counts, input mode).
Lesson: when a click is Refused for geometry reasons, believe it — the
widget's arranged size is ground truth, not the designer's preview.

## Input proofs: the handled-tick metric (H2)

Apply held/released input via the InputToolset during PIE; read back
`bHasHandler` and `handledTicks` per press, corroborated with world state
(projectile census, component read-backs). This distinguishes three failures
that look identical on screen: "input system ate it" vs "handler ran" vs
"nothing is bound". Proving-ground baseline: 0/false before the input-config
fix; bHasHandler true, 2 handled ticks per press, 5 live projectiles after.

## Real FPS numbers (H3)

`StatsToolset.GetFrameTimings` during PIE gameplay; sample repeatedly
(8 samples over ~12 s) and report frame / game-thread / render / RHI / GPU
separately. Report the cap when you're at it: "60 FPS" at a 60 cap means
"≥60 with unknown headroom" — the thread timings are what prove headroom.

## Python harness rules (H4)

- **Call BP functions from Python as snake_case methods** on the live
  instance (`pc.tree_save_now(0)`); the CamelCase attribute does not exist.
  `obj.call_method('TreeSaveNow', (0,))` also works.
- **execute_python returns only the LAST top-level expression's value.** A
  `json.dumps(...)` inside an if/else returns EMPTY (looks like a dead
  editor). Build the dict in branches; end with a bare top-level
  `json.dumps(out)`. **`time.sleep` is banned inside** — poll from the outer
  client process.
- Viewport camera: the static `EditorLevelLibrary.set_level_viewport_camera_info(loc, rot)`
  (2 args, with a matching get for read-back). The LevelEditorSubsystem
  namesake demands a third `viewport_config_key` argument.
- The Message Log window reopens floating after PIE sessions and photobombs
  desktop screenshots: close it (EnumWindows → title match → WM_CLOSE), then shoot.
- `get_all_actors_of_class(world, unreal.Actor)` over a streaming PIE world
  can exceed the client timeout — query the SPECIFIC class, and never
  mid-heavy-stream if a lighter probe will do.

## Sequencer CameraCut binding (E1)

A CameraCut section's camera binding **cannot be set from Python** (three
measured failures). Use the MCP toolset call
`SequencerScripting.MovieSceneSectionExtensions.SetCameraCutBinding` with
`section={refPath}`, `cameraBinding={bindingId: "<dashed GUID>", sequence={refPath}}`,
`rootSequence={refPath}` — and read the bindings back after setting.
Adjacent limit: `CineCameraComponent` exposes no look-at tracking property in
this build — aim shots by keyframed transforms. (Transform keys can be
edited in place via scripting channels: bindings → tracks → sections →
`get_all_channels()`; `k.set_value(float)` rewrites a key without touching
CameraCut bindings — registry C6.)

## MRQ jobs: ensure default settings or render nothing (E2)

A hand-built Movie Render Queue job renders **zero passes with no error**:
in 5.9 the beauty pass is not implicit. Recipe, in order: (1) build the job;
(2) set output/PNG/AA settings on the job's configuration; (3) call
`MoviePipelineEditorLibrary.ensure_job_has_default_settings(job)` (adds the
deferred pass + GameOverrideSetting); (4) queue. Proving config: 1920×1080,
24 fps, PNG sequence, spatial AA ×4, temporal ×2 (504 frames in 98 s).
Call order matters — settings first, ensure-defaults second.

## Capture routes and their artifacts (G4)

- `CaptureEditorImage` photographs whatever window covers the viewport (a
  floating Message Log produced five identical useless "proofs" in one pass).
- SceneCapture2D avoids the UI but: (1) exporting in the same call as
  `capture_scene()` returns the **previous** frame (one-frame lag — pose +
  capture in one call, wait several seconds of editor ticks, export in a
  separate call); (2) a capture aimed at an unloaded WP cell renders black
  void even when generation there succeeded (pin the cell first, verify a
  ground trace hits); (3) it renders foliage near-black and darker than the
  live viewport — placement/coverage proof only, never color/art verdicts.
  Art proof wants a viewport or PIE capture.
