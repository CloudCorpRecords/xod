# xod-unreal-mcp — the pack's MCP server

A stdio MCP server exposing the Xod Unreal Pack to any MCP-capable agent
(Xod first; the surface is agent-agnostic MCP on purpose — see
`../docs/XOD-INTEGRATION.md`).

**Contract:** every tool result is a JSON object whose first field is `ok`,
carrying the read-back values used for the assert. Errors are
`{ok:false, error, context}`. No tool returns a bare "success".

## Tools (v0.1.1)

The two TreeBridge verbs use the plugin's tuple contract (Pass 14): the C++
verbs are `void` + out-params because UE's Python glue drops out-params on
bool returns. Verb 1 (`add_variable_to_blueprint`) returns `(ok, report)`;
verb 2 (`add_component_to_blueprint`) returns
`(ok, constructs_in_spawn, report)` on EVERY path, failures included — a
failure report always reaches the caller.

Implemented (full logic; editor-backed ones need a live UE 5.9 editor with
the TreeBridge plugin loaded and its MCP server enabled):

| Tool | What | Upstream |
|---|---|---|
| `treebridge_add_variable` | TreeBridge verb 1: add int/float/bool BP variable, compile, independent property-class read-back | registry A1 (PROVEN) |
| `treebridge_add_component` | TreeBridge verb 2: SCS add + in-verb spawn test; `constructsInSpawn` must be true | registry A2 (PROVEN) |
| `verify_actor_grounded` | Trace-grounded placement check (gap in cm) | registry D1 |
| `census_actors` | Loaded-actor census (carries the D10 loaded-only caveat) | registry H4/D10 |
| `scan_compile_log` | Local scan for "Failed to compile" — the L6 copy-completeness rule | registry L6 |
| `describe_editor_toolsets` | Discover the connected build's real MCP surface | registry B2 |

Stubbed (signature + spec only; return `ok:false, error:"not_implemented",
status:"DESIGNED"`): verbs 3–15 (`treebridge_set_variable_default`,
`treebridge_set_object_property`, `treebridge_get_blueprint_summary`,
`treebridge_compile_blueprint_and_report`, `treebridge_spawn_grounded`,
`treebridge_pin_cells_for_area`, `treebridge_line_trace`,
`treebridge_spawn_physics_prop`, `treebridge_save_and_verify`,
`treebridge_capture_at`, `treebridge_census_actors`,
`treebridge_assert_actor`, `treebridge_set_hero_skin`) plus
`treebridge_spawn_actor` (spec wall-table only). A stub graduates when its
verb is built and PROVEN on the proving ground — see
`../docs/ITERATION-PROTOCOL.md`.

## Run

```bash
pip install ./helpers ./mcp-server   # from the pack root
xod-unreal-mcp                      # stdio server
# or, from a source checkout:
PYTHONPATH=mcp-server/src python -m xod_unreal_mcp
```

Config (environment): `UE_MCP_URL` (default `http://127.0.0.1:8123/mcp`),
`UE_MCP_TIMEOUT` seconds (default 120).

Editor prerequisites: Unreal Editor 5.9 with the ModelContextProtocol plugin
enabled (MCP endpoint live) and the TreeBridge plugin installed for the two
`treebridge_*` implemented verbs. Without a live editor, editor-backed tools
return `{ok:false, error:"editor_unreachable", ...}` — a data answer, not a
crash.

## Test

```bash
python tests/smoke_mcp.py   # from the pack root; starts the server, lists
                            # tools, exercises the ok-contract end to end
```
