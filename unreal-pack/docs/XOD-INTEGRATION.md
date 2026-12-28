# Xod Integration Spec — how the pack plugs into Xod

*Status: SPEC ONLY (v0.1.0). No Xod code changes in this lane. This document
says what Xod will do later, what the pack guarantees now, and what stays
pack-side forever.*

## Shape of the integration

Xod is an agent harness; the pack is an MCP server + a C++ editor plugin +
a Python helper library. The integration point is the MCP server:

```
Xod (agent) ──MCP (stdio)──► xod-unreal-mcp ──MCP (loopback HTTP)──► Unreal Editor
                                  │                                      ▲
                                  └── treebridge_helpers (Python)        │
                                              TreeBridge plugin (C++ verbs,
                                              loaded in the editor)
```

- Xod registers `xod-unreal-mcp` as one of its MCP servers (command:
  `xod-unreal-mcp`, env: `UE_MCP_URL`, `UE_MCP_TIMEOUT`). Tool names are the
  pack's public contract (`treebridge_*`, `verify_*`, `census_actors`,
  `scan_compile_log`, `describe_editor_toolsets`).
- The pack is **agent-agnostic**: the same server serves Muse, or any
  other MCP client, unchanged. That is deliberate (the maintainer's open-control
  stance: other harnesses may drive the same supported surface). Nothing in
  the tool contract is Xod-specific; Xod-specific behavior lives in Xod.

## What the pack guarantees Xod

1. **The ok-contract.** Every tool result is a JSON object whose first field
   is `ok`, carrying the read-back values used for the assert; errors are
   `{ok:false, error, context}`. Xod never has to parse prose or a log to
   know whether a tool worked.
2. **Honest tool states.** Tool descriptions carry their status:
   `[IMPLEMENTED ...]` vs `[STUB — DESIGNED upstream]`. A stub returns
   `not_implemented`; Xod can plan around it instead of discovering it.
3. **Discovery over assumption.** `describe_editor_toolsets` exposes what
   the connected editor build actually serves. The editor-side MCP surface
   differs per build; Xod should describe before it assumes (registry B2).
4. **A versioned update track** (below) so Xod can tell exactly which pack
   it is running and what changed.

## The update track — how Xod pulls pack updates

Package-index thinking, no magic. The pack repo publishes three artifacts
per release:

| Artifact | What it is | Consumer use |
|---|---|---|
| `VERSION` | the pack's semver | "which pack am I running?" |
| `registry/registry.json` | machine-readable index of every tool/recipe/wall: id, status (PROVEN/DESIGNED/SPIKE/SUPERSEDED), type, proof pointer | diff tool states between versions; know what graduated |
| `CHANGELOG.md` | human/agent-readable per-version changes, keyed by registry id | decide whether an update matters; plan around corrections |

**Check:** fetch `VERSION` + `registry.json` from the pack's distribution
point (git remote today; a package index later — the contract is the files,
not the transport). Compare `pack_version` against the installed one.

**Diff:** compare `registry.json` entries by `id`: new entries, status
transitions (DESIGNED→PROVEN = a stub can graduate; PROVEN→SUPERSEDED = a
recipe you use was corrected — read the changelog entry before continuing to
use it), and `duplicate_id` flags (upstream id collisions to be aware of).

**Pull:** update the installed components (plugin via the BuildPlugin route,
registry A4; Python packages via pip from the repo), re-run the pack's
tests (`tests/smoke_mcp.py`, `tests/test_helpers_local.py`), and only then
advertise the new tool states to agents. A failed test = stay on the old
version and file the failure as a gap report.

**Cadence:** the game lane syncs the registry as passes land (see
ITERATION-PROTOCOL.md). Xod checks the track when starting Unreal work, not
on a timer — a game session pins the pack version it started with.

## The gap-log rule (feedback into the loop)

When a Muse (or any agent) using Xod hits a pack limitation — a missing
verb, a stub it needed, a recipe that didn't hold, an editor wall the pack
doesn't document — it files a **gap report** instead of silently working
around it. A gap report is a registry-shaped note: what was attempted, what
happened (exact error/output), the project/build context, and the workaround
used if any. Gap reports land with the game lane / pack maintainers and
enter the iteration loop at step 1 (registry first). This is the mechanism
the maintainer specified for Xod generally — a gap in the tool becomes an update to
the tool — applied to this pack concretely.

## What Xod changes later (not in this lane)

1. Register the MCP server in Xod's tool configuration, with the editor
   endpoint configurable per machine (the editor may be on the user's own
   machine, not Xod's host — `UE_MCP_URL` already allows that).
2. A presence check before Unreal work: editor reachable? plugin loaded?
   (Probe: `describe_editor_toolsets` + a `treebridge_*` stub call's
   structured answer distinguishes "no editor" from "no plugin".)
3. Surface pack version + registry status counts in Xod's session info, so
   a user can see which pack is live.
4. Wire the gap-log rule into Xod's agent instructions for Unreal tasks.
5. (Later) A pack-update action implementing the check/diff/pull contract
   above.

## What stays pack-side

- All verb implementations, helper snippets, recipes, and the registry.
- The ok-contract and tool naming. Xod adapts to the pack, not vice versa —
  the same pack must serve other agents unchanged.
- The driver-crash companion: Xod may *link* it when an editor crash is
  diagnosed; it is never a tool and Xod must not present its mitigations as
  fixes.
