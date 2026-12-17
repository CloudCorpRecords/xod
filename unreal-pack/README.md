# Xod Unreal Pack

**The missing authoring layer for AI-driven Unreal Engine development** —
everything an agent needs to *build* in Unreal, not just read it: a C++
editor plugin of self-verifying Blueprint verbs (TreeBridge), an MCP server
that exposes them to any agent, a verified Python helper library, and the
recipe book of techniques (and walls) that a real project paid for in real
hours.

Born on the TreeWorld proving ground (UE 5.9), where every single piece
exists because something real broke first. The full evidence — captures,
read-backs, measurements — lives in the registry: `registry/TOOLS-REGISTRY.md`
(180 entries at v0.5.2). If it isn't in the registry, it doesn't ship.

## Why this exists

Unreal's Python + MCP surface is wide, but it has hard dead-ends exactly
where an agent needs to *author* content: adding a float variable to a
Blueprint **crashes the editor**, components added from Python may never
construct, traces return data only through string parsing, placed physics
props sit inert in World Partition levels. Every one of those failures is
*silent*. So the pack's design rule, applied everywhere:

> **Every verb asserts and reads back. A tool that cannot verify its work
> returns an error — never a silent success.**

Every MCP tool result is a JSON object whose first field is `ok`, carrying
the read-back values used for the assert; errors are
`{ok:false, error, context}`.

## What's in the pack

| Piece | Where | What |
|---|---|---|
| **TreeBridge plugin** | `plugin/TreeBridge/` | C++ editor plugin: 15 verbs (spec: upstream `BRIDGE-PLUGIN-SPEC.md`). Verbs 1–2 PROVEN (`AddVariableToBlueprint`, `AddComponentToBlueprint` — both `void` + out-param tuple returns, Pass 14); 3–15 DESIGNED. **Source synced from the proving ground in Pass 14** (docs/SYNC-GAPS.md G1). |
| **MCP server** | `mcp-server/` | `xod-unreal-mcp` (stdio). 20 tools: the 2 proven verbs + 4 helper checks implemented; the remaining verbs stubbed with their spec signatures and honest `not_implemented` answers. |
| **Helper library** | `helpers/` | `treebridge-helpers` (Python): raw editor-MCP client, in-editor Python facade, verification helpers (grounded check, actor census, compile-log scan, heightmap census). |
| **Recipes** | `recipes/` | The techniques, written for strangers: DSL cheat-sheet, placement/physics/streaming, characters, world systems, PCG + terrain, verification + filming. |
| **Registry (the track)** | `registry/` | `TOOLS-REGISTRY.md` (canonical) + generated `registry.json` — the machine-readable index consumers diff against. |
| **Driver Crash Companion** | `driver-crash-companion/` | **Separate, and not a tool:** diagnostics + mitigations + recovery for the NVIDIA 617.42 editor GPU-crash family. No fix exists; none is claimed. |

## Install (into your UE 5.9 project)

1. **Plugin:** copy `plugin/TreeBridge/` into
   your project's `Plugins/TreeBridge/`, enable it in the `.uproject`,
   restart the editor. (Builds from source via RunUAT BuildPlugin if no
   prebuilt binaries match your platform — registry A4.)
2. **Editor MCP:** enable the engine's ModelContextProtocol plugin so the
   editor serves its MCP endpoint (default `http://127.0.0.1:8123/mcp`).
3. **Python side:** `pip install ./helpers ./mcp-server`, then register the
   MCP server with your agent (below).

## How an agent (Xod, or any MCP client) uses it

```jsonc
// MCP client configuration
{ "mcpServers": {
    "xod-unreal": {
      "command": "xod-unreal-mcp",
      "env": { "UE_MCP_URL": "http://127.0.0.1:8123/mcp" }
    }
} }
```

The surface is **agent-agnostic MCP on purpose**: Xod is the first consumer
(the integration spec is `docs/XOD-INTEGRATION.md`), but nothing in the tool
contract is Xod-specific — any harness can drive the same supported surface.
Tool descriptions carry their status (`[IMPLEMENTED]` / `[STUB — DESIGNED]`),
so an agent can plan around what exists instead of discovering gaps live.

## The update track + iteration protocol

The pack is downstream of a living proving ground, and it is *expected* to
be corrected. The loop (full text: `docs/ITERATION-PROTOCOL.md`):

1. The game lane proves/fixes/breaks something → the **registry entry**
   changes in the same work stage (markdown is the one source of truth).
2. The registry is synced here; `tools/sync_registry.py` regenerates
   `registry.json`.
3. Status transitions drive pack work: DESIGNED→PROVEN graduates a stub;
   a corrected claim updates the shipped recipe in the same sync.
4. Each sync bumps the **semver** version (`VERSION`) with a `CHANGELOG.md`
   entry keyed by registry id. Consumers check/diff/pull per the update-feed
   contract in `docs/XOD-INTEGRATION.md`.
5. Agents that hit a pack limitation file a **gap report** (registry-shaped)
   back into the loop — a gap in the tool becomes an update to the tool.

## Contributing

Open to everyone — see `CONTRIBUTING.md`. The quality gate is evidence: a
tool or entry earns PROVEN only with a read-back or capture on record.
DESIGNED/SPIKE contributions are welcome from anyone.

## License

MIT for our code (plugin, helpers, MCP server, docs) — see `LICENSE`,
including its scope note: **Epic's engine code is never ours to license**;
the plugin links Unreal editor APIs the way all plugins do and contains no
Epic code. Unreal Engine is licensed under Epic's EULA, separately. No Epic
endorsement is implied.
