# PCG authoring + terrain QA

*Registry: G1, G2, G3, D7, D8, D9, D12.*

## PCG graph authoring: the three silent traps (G1)

1. The weighted mesh selector's entries can't be set from Python (protected
   struct) and `UpdateNode` can't touch the read-only selector — set entries
   via the ObjectToolset `SetProperties` with a JSON string at
   `descriptor.staticMesh`.
2. Create Points Grid defaults to **World** coordinate space: a volume placed
   away from origin generates points at the origin and culls everything —
   the graph "works" and produces nothing. Set `coordinateSpace=LocalComponent`.
3. A PCGVolume's base box is 2×2×2 m, so world size = actor scale × 2.
   Everyone's first size guess is inverted by this.

Regeneration note: `UpdateNode` on a live instance triggers regeneration by
itself. Proven output: one forest volume → 395 instances (233 trees / 105
bushes / 57 rocks); one city volume → a 48-house district on a 24×30 m grid.
Known v1 limits, stated honestly: no path/water exclusion masks yet, grid
houses can touch at corners, all generated houses face one way.

## Read a PCG graph before you fix it (G2)

Iterate `graph.get_editor_property('nodes')`, call `node.get_settings()` —
the settings object's class name identifies the node type and its editor
properties carry the real values. G2 reads the graph's *intent*; the audit
below measures its *output*. Either alone misleads.

## Spawn + execute volumes programmatically (G3)

There is **no Python generate method** on PCGComponent in this build
(`regenerate_in_editor` is a bool, not a callable), and duplicating a PCG
volume **copies its generated output** (a stale duplicate wearing the
source's instances). The working route is the PCGEditorSubsystem toolset:
`SpawnGraphInstance {graph, name, transform}` (scale follows the ×2 rule) →
get the component path from Python → `ExecuteGraphInstance` → poll ISM
instance counts until stable. Per-region parameters = **graph clones**:
duplicate the graph asset, edit the clone's sampler density directly on the
settings object, and edit the weighted spawner's entries **in place** on the
selector object (the property is read-only; the returned selector object is
mutable — never set it back onto the settings). `ExecuteGraphInstance`
returns an empty message list on success; the ISM counts are the proof.

## The placement audit: is the scatter actually wrong? (D7)

A "floating boulders" defect report survived two passes of theorizing before
anyone measured. Audit: pin the PCG actor + landscape proxies (B3); for each
ISM instance, `get_instance_transform(i, True)` and line-trace the same XY
with the PCG actor in the trace ignore list; compare instance Z (and
mesh-bounds-adjusted base Z) against traced ground; trace bare terrain
nearby as a control. Verdict on the proving ground: all 395 instances at
ground height (diff 0.0) — the "floaters" were ridge-top boulders (the mesh
pivots at center, so correct ones sit half-buried) read against the canopy
in one photograph. Visual suspicion is not a root cause; this audit is the
generic "is my PCG placement actually wrong?" test.

## Heightmap QA: census the derivatives (D8) + the smoothstep fix (D9)

Sampled heightmap values can all be sane while a hard mask edge bakes a
cliff into the terrain (proving ground: 166.5 m step in one meter, rendered
as a dark "fin" misattributed to materials for two passes). Census
adjacent-sample differences before import: healthy = max step ~2.3 m, zero
steps > 4 m; broken = 701 steps > 4 m. The pack ships this as
`heightmap_census` in treebridge_helpers. Root-cause pattern: a carve
applied with a hard mask (`where(dist < 110, carved, original)`) walls along
the mask contour. Fix: fade with a smoothstep over a distance band —
`fall = smoothstep(135, 45, dist)`, `h = mix(h, carved, fall)` — regenerate,
re-import, re-run the census before capturing anything. Rollback = re-import
the previous heightmap.

## Baked world maps: offline heightfield beats a live capture (D12)

For an in-game map: (1) load all WP cells in the EDITOR world first (fly the
level camera over a grid, ~2.5 s dwell each, or traces miss unloaded cells);
(2) trace a regular grid down (a 168×168 grid over 100.8 km hit 28,224/28,224;
read hits via `export_text()` + ImpactPoint regex); (3) render offline (PIL):
hypsometric tint bands + hillshade from the grid gradient + roads + labels;
(4) import as a texture and drive the player marker with the same
world→pixel mapping used in the render. Why not SceneCapture2D: one-frame
lag + near-black foliage (G4). Bonus: the heightfield is ground truth — it
corrected the proving ground's own assumption about where its lake was.
