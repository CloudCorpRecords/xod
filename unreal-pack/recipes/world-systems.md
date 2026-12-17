# World systems: water, sky, save/load

*Registry: F1, J1, L5 (+ C4 dialect, D10 transience).*

## WaterBodyLake renders only near your working area (F1)

Symptom: a `WaterBodyLake` renders half a lake with a straight cut through
the center, while its spline/data cover the full ellipse, identically across
respawns (identical partial patches across respawns = not stale data).
Fix: `WaterBodyLakeComponent.always_generate_water_mesh_tiles = True`.
Supporting recipe: spawn the **WaterZone first**, sized/placed on the lake,
before the body registers; if spline edits don't rebuild the info mesh,
toggle `set_water_body_static_mesh_enabled(True)` once (forces the rebuild —
verify the new info mesh's bounds cover the spline), then turn it back off.
When to flip the flag: small/medium lakes and editor verification — the
default exists so huge worlds generate tiles around the camera at runtime.

## Atmosphere sun: the white-1.0 ceiling (J1)

In this 5.9 build with `atmosphere_sun_light` on, the SkyAtmosphere treats
sun color/intensity as physical inputs: a warm sun color (255,214,170)
crushes the sky to dark slate; intensity 2.7–3.2 blows out orange; ≥1.35
darkens the sky. Working recipe: sun **white, intensity 1.0**; the *angle*
does the warmth (pitch −58 / yaw 222 in the proving grade); SkyLight 1.0
real-time capture; fog density 0.0012 / falloff 0.3; golden feel from an
unbound PostProcessVolume grade (saturation 1.10, contrast 1.04, gain
(1.05, 1.00, 0.94), exposure +0.1, bloom 0.35, vignette 0.28). Also check
`rayleigh_scattering_scale` — ours was found at 1.0 vs the engine default
0.0331 (30×) and had to be restored. Named limit: a true low-sun sunset is
not achievable through this build's atmosphere sun; it needs a sky
material/HDRI decision. Adjacent trap (K7): `unreal.Color`'s positional
constructor maps **(b, g, r, a)** — verify stored colors via `(c.r, c.g, c.b)`.

## Save/load that actually round-trips (L5)

- Data layer: a `USaveGame` Blueprint with fields added via TreeBridge
  verb 1 (verified read-backs). TreeWorld's: PosX/PosY/PosZ (float),
  TimeIdx/WeatherIdx (int), SlotLabel (string).
- **Save/load logic lives in the game's own graphs, never in the Python
  harness**: writing values onto a save-game *instance* from Python fails
  ("cannot be edited on instances" — verb-1 variables carry no instance-edit
  flag). The graph route (DSL dialect in blueprint-dsl-cheatsheet.md)
  round-trips exactly: save → move pawn + change state → load → position,
  time, weather restored.
- Widget wiring (3 slots: New/Load/Delete+confirm via
  DeleteGameInSlot/DoesSaveGameExist) is plain UMG construction on top of the
  proven API.
- Remember D10: time/weather restore through a placed DayNight actor is
  best-effort while its WP cell is unloaded; position restore is unaffected.
  The durable fix is subsystem-held state (designed, not built).
