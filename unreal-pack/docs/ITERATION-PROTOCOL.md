# The Iteration Protocol — how the pack stays true

The pack is downstream of a living proving ground (the TreeWorld project).
The game lane keeps hitting walls, proving fixes, and occasionally breaking
things that used to work. This protocol is the concrete loop that turns that
into pack updates. It is a procedure, not an aspiration: every step names an
artifact and an owner.

## The one source of truth

**`TOOLS-REGISTRY.md` (markdown) is canonical.** It lives with the game lane
(`~/workspace/unreal-agent-fork/TOOLS-REGISTRY.md` upstream) and is mirrored
into this repo at `registry/TOOLS-REGISTRY.md` on each sync.
`registry/registry.json` is **generated** from the markdown by
`tools/sync_registry.py` — never edit the JSON by hand. If the JSON and the
markdown disagree, the markdown wins and the JSON is regenerated.

## The loop

```
game lane proves / fixes / breaks something in a pass
        │
        ▼
1. REGISTRY FIRST. In the SAME work stage, the lane adds or edits the
   registry entry: problem, invoke route, proof (capture / read-back /
   measurement), status. No entry, no ship — a trick that isn't in the
   registry doesn't exist as far as the pack is concerned.
        │
        ▼
2. STATUS TRANSITIONS drive pack work:
   - DESIGNED → PROVEN (a read-back or capture lands):
       implement (or graduate) the corresponding pack piece in this repo —
       a stub MCP tool becomes a real one, a recipe is written/updated.
   - PROVEN → corrected/superseded (a later pass disproves it — e.g.
     registry L4's VT theory, corrected by L6): update the pack piece in
     the same sync, and mark the old claim superseded in the changelog.
     Shipping a known-wrong recipe is worse than shipping a stub.
   - New wall measured (no fix yet): add the wall to the recipe/known-limits
     docs. A wall you know about is a tool.
        │
        ▼
3. SYNC. Copy the updated TOOLS-REGISTRY.md into registry/, run
   `python3 tools/sync_registry.py`, commit the regenerated registry.json.
        │
        ▼
4. VERSION + CHANGELOG. Bump per the rules below; one CHANGELOG entry per
   sync naming: entries added/changed (by registry id), tools graduated
   (stub → implemented) or corrected, and the pack version. The changelog
   is the diff a consumer reads (see the update-feed contract in
   XOD-INTEGRATION.md).
        │
        ▼
5. TESTS. `python3 tests/test_helpers_local.py` and
   `.venv/bin/python tests/smoke_mcp.py` (or the installed equivalents)
   must pass before the sync commit lands. A tool whose contract changed
   gets its smoke coverage updated in the same commit.
```

## Who does what

- **Game lane (TreeWorld passes):** owns the registry. Proves things, breaks
  things, writes entries in the same stage. Does not edit this repo.
- **Pack maintainer (this repo; the maintainer + Tree to start):** runs syncs, keeps
  tools/recipes faithful to the registry, owns versioning and releases.
- **Xod (and any consuming agent):** consumes the track (XOD-INTEGRATION.md)
  and files gap reports back — a gap report is an input to step 1, not a
  support ticket (see the gap-log rule in XOD-INTEGRATION.md).
- **Contributors:** same loop, via PR (CONTRIBUTING.md). The evidence gate
  is identical for everyone: PROVEN requires a read-back or capture on record.

## Versioning (semver, pack-level)

The pack version lives in `VERSION` and in `registry.json` (`pack_version`).

- **PATCH** — recipe/doc corrections, registry syncs with no tool-contract
  change, superseded-claim fixes.
- **MINOR** — a stub graduates to implemented, a new tool/recipe lands, a
  new registry section is picked up.
- **MAJOR** — a tool's contract changes incompatibly (result shape, tool
  name, required arguments) or the plugin's verb set changes incompatibly.

Component versions (plugin, MCP server, helpers) track the pack version at
release time; between releases they may run ahead in their own pyproject /
uplugin files, and the release commit reconciles them.

## What "breaking" means here

When a pass breaks something the pack ships (a route stops working on a new
engine build, a verb's behavior changes), the registry entry is corrected
first, the pack piece is fixed or marked in the same sync, and the changelog
says so in plain words. Iteration is the product: the pack is expected to be
wrong sometimes and to say so quickly.
