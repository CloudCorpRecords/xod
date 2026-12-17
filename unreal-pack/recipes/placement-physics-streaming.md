# Placement, physics, and World Partition streaming

*Registry: D1–D6, D10, D11, B3, B4. These are the techniques that keep placed
content on the ground, physics awake, and characters alive in a streamed world.*

## Never place by guessed Z (D1)

Before placing anything, line-trace down at the target XY (editor world,
`SystemLibrary.line_trace_single`, Visibility channel) and set Z from the hit;
read the final gap back. Mesh pivots matter: read the bounding box and place
by the *base*, not the origin (some meshes pivot at center — see the PCG audit
in pcg-and-terrain.md). Practical trap: `HitResult` fields are protected in
Python and `BreakHitResult` is not exposed — parse `ImpactPoint` from
`hit.export_text()` (regex) or `hit.to_dict()`. The pack's
`verify_actor_grounded` helper does exactly this.

## Slopes: many small patches, never one big disc (D2/D3)

Ground-detail discs fitted as one large tilted patch float at the edges or
bury at the center. Use many small overlapping patches, each traced to its
own local height, flat. To make a gameplay area read as a *place*: dirt
patches under the action, grass tufts with the usage lane kept clear, a
fence/backstop line to close the space, scatter rocks — all trace-grounded.

## Physics props must be Blueprint instances (D4)

Placed StaticMeshActors in a World Partition level have **inert rigid bodies
in PIE** — `is_simulating_physics()` reads True, mass reads 100 kg, and
impulses/teleports change nothing (measured four ways). Make the prop a
Blueprint with a StaticMeshComponent template; set simulate-physics **via the
method call on the component's `body_instance`** (not an editor property in
this build); place instances of the BP. Start-asleep bodies wake on impulse.
Tune impulse to prop mass/scale (90,000 launched rescaled barrels over a
fence; 40,000 was right).

## The gravity gate: never let a character stand on a floor streaming can remove (D5/D6)

A title-screen attract tour in a WP world kills the idle pawn: streaming
follows the view, the spawn cell unloads, the pawn falls and dies at KillZ.
Same failure at NPC scale when a walker's cell loads late.

**Pattern (one pattern, two call sites):**
1. On begin (title PC / walker BeginPlay): set CharacterMovement GravityScale 0.
2. Each tick, probe a long downward trace; restore gravity 1 **only on a floor hit**.
3. Keep a generous tick-count failsafe so nothing hangs forever.
4. Set a sane KillZ (this project: −3000; the default −1048575 is "fall forever").

## WP pinning from Python — the Guid-struct route (B3; B4 for raw toolset calls)

- `unreal.WorldPartitionBlueprintLibrary.get_actor_descs()` returns descriptors
  whose `guid` is a Guid **struct**; pass the structs themselves to
  `pin_actors([...])`. For an area: `get_intersecting_actor_descs(Box(...))`,
  filter by label, pin, then poll `get_all_level_actors()` (loading is async).
- Python still cannot *construct* an FGuid from text — you never need to if
  you take structs from the descriptors. Two lanes lost time conflating these.
- Raw toolset route instead? `PinActors` wants **hyphenated** GUID strings
  (8-4-4-4-12); the undashed hex from `guid.to_string()` is rejected with a
  misleading "no actor descriptor with that GUID".

## Placed systems actors are transient (D10) — design rule

A placed singleton (time/weather, quest state) streams in and out with its
cell; editor pins do not hold it in PIE; `get_all_level_actors()` returning
37 of 999 actors proves nothing about the other 962 (check actor **descs**
for existence). Rule: always-on gameplay state belongs in a
WorldSubsystem/GameInstanceSubsystem, or the actor's cell must be Always
Loaded. Any graph doing GetActorOfClass on a placed systems actor must
tolerate null.

## Pre-load a far point of interest (D11)

A cinematic shot (or approach) beyond the streaming envelope shows missing
ground even when content is healthy. Recipe: a tiny BP with a
`WorldPartitionStreamingSourceComponent` (TreeBridge verb 2 adds it cleanly),
one `StreamingSourceShape` (radius ~30000, `use_grid_loading_range` True) on
the placed instance — and the critical step: set the **actor's**
`is_spatially_loaded` to **False** so the anchor itself is always resident
(a spatially-loaded anchor unloads with its own cell and takes the source
with it).
