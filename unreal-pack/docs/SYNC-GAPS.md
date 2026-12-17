# Sync gaps — what this pack still needs from the proving ground

Honest list, updated at pack v0.1.2. Each gap names what is missing, where
the real thing lives, and who can close it. Nothing here is papered over in
the pack: where a gap touches shipped code, the code says so at the point
of use. **Status at v0.1.2: G1, G2, G3 RESOLVED (see the pack-lane
resolution section at the bottom); G4 RESOLVED by the game lane in
Pass 19 (live-editor end-to-end, see the Pass 19 section at the bottom);
G5, G6, G7 were closed upstream by the game lane in Pass 14.**

| # | Gap | Where the real thing lives | Closes it |
|---|---|---|---|
| G1 | **TreeBridge C++ source is not in this repo.** `plugin/TreeBridge/` contains only SYNC-NEEDED.md. The MCP server's two implemented verbs call the plugin in the editor; without the synced source, consumers cannot build the plugin. | Razer: `<TreeWorld>/Plugins/TreeBridge/` | Game lane (owns the Razer) — copy per plugin/TreeBridge/SYNC-NEEDED.md checklist — **RESOLVED: source copied Pass 14 (game lane) and committed with pack v0.1.1; see verification + resolution sections below** |
| G2 | **Verb 1's exact Python symbol is unconfirmed.** The MCP server calls `unreal.TreeBridgeLibrary.safe_add_variable` (constant `TB_ADD_VARIABLE_FN` in server.py). Verb 2's symbol (`add_component_to_blueprint`) is recorded verbatim in registry A2; verb 1's is not recorded anywhere in the registry/spec text. | Plugin source (G1) / a one-line probe in a live editor | Game lane, with G1 — **RESOLVED: symbol is `add_variable_to_blueprint` (Pass 14 probe); server.py corrected in pack v0.1.1** |
| G3 | **Helper library is a clean-room rebuild.** `helpers/treebridge_helpers/` is rebuilt from registry-recorded behavior (B1/B2/D1/D8/D10/L6). The originals (`p9_lib.py`, `mcp.py`) may differ in details — e.g. the exact argument key the build's Python-execution tool expects, and the CaptureEditorImage argument shape. Snippets are marked with their registry provenance; none are claimed live-verified in this lane. | Razer: `C:\Users\cloud\tree-ue\p9_lib.py`, `mcp.py` | Game lane — diff + correct; corrections flow through the iteration protocol — **RESOLVED: diffed Pass 14 (material differences in the verification section below); pack helpers corrected in v0.1.1, see resolution section** |
| G4 | **No live-editor test was possible in this lane.** The MCP server starts, lists 20 tools, and honors the ok-contract (tests/smoke_mcp.py, run 2026-12-13). Editor-backed tools were exercised only to the `editor_unreachable` path. First live run against a real editor + plugin is a proving-ground task. | A machine running UE 5.9 + TreeBridge | Game lane / first consumer — **RESOLVED Pass 19 (2026-12-14): live end-to-end against the TreeWorld editor; three helper bugs found and fixed in v0.1.2 — see the Pass 19 section at the bottom** |
| G5 | **Spec/registry drift in BRIDGE-PLUGIN-SPEC.md.** The spec (v0.1, Pass 9) still marks SafeAddVariable `[SPIKE]` and its spike record says AddComponent was "not attempted"; the registry records both PROVEN (A1 Pass 9; A2 Pass 11). The pack follows the registry (the newer record). The spec should be revved to v0.2 by its owner. | `~/workspace/unreal-agent-fork/BRIDGE-PLUGIN-SPEC.md` | Game lane (spec owner) — **DONE Pass 14: spec is now v0.2, both verbs PROVEN** |
| G6 | **Registry A3 is stale in one line.** A3's proof field says "the verbs themselves are unbuilt except A1" — A2 was built and proven in Pass 11 (its own entry says so). A3 also lists build order "AddComponent next", already done. Flagged for the game lane; the pack does not silently edit the upstream registry. | TOOLS-REGISTRY.md entry A3 | Game lane — **FIXED Pass 14** |
| G7 | **Registry id collisions: K3, K4, K5 each name two different entries** (the original known-limits set, and a second Pass 13 set covering UMG traps / canvas slots / widget DSL). `tools/sync_registry.py` flags them via `duplicate_id` in registry.json. Renumbering (e.g. the Pass 13 set → L9–L11) is an upstream decision — citations in pass records reference the current ids. | TOOLS-REGISTRY.md | Game lane — **RESOLVED Pass 14: Pass 13 set → L9/L10/L11; a fourth collision (K6, AIvsAI facts) found in the same sweep → L12; downstream citation updated** |

## Registry/spec staleness found while packaging (reported, not fixed)

Per the lane rules, the game lane owns the registry; these are listed here
for it to action: **G5, G6, G7** above. Everything else in the registry that
the pack relied on checked out against the ledger record (statuses,
proof paths, and the L4→L6 supersession are all internally consistent).

## Game-lane verification — Pass 14, 2026-12-13 (this section is game-lane verified)

**G1 — CLOSED.** Source copied 2026-12-13 from
`C:\Users\cloud\Documents\Unreal Projects\TreeWorld\Plugins\TreeBridge\`
into `plugin/TreeBridge/` (uplugin + Build.cs + Public/Private source +
Config/FilterPlugin.ini; `Binaries/` and `Intermediate/` excluded per the
checklist). Two `.bak-pass11` backup files that sit beside the live source
on the Razer were also excluded — they are editing backups, not source.
SYNC-NEEDED.md was removed: its condition is met. The `.uplugin` module
type is Editor, as the checklist requires. The PC_Float guard is present
verbatim in the copied `TreeBridgeLibrary.cpp`. The scratch-project load
test (checklist step 2) is still a consumer-side step; the plugin is
live-proven daily inside TreeWorld itself.

**G2 — ANSWERED.** Live-editor probe (editor pid 90860, UE 5.9.0-61469031),
2026-12-13: `unreal.TreeBridgeLibrary.add_variable_to_blueprint` exists;
`unreal.TreeBridgeLibrary.safe_add_variable` does **not**. The MCP
server's `TB_ADD_VARIABLE_FN = "safe_add_variable"` is wrong and verb 1
will fail against a real editor until the pack lane changes it to
`add_variable_to_blueprint`. (`add_component_to_blueprint` and
`get_variable_type` also confirmed present.)

**Wart mechanism — characterized AND FIXED in Pass 14 (was: registry
A2's open wart).** The verbs returned `bool` + out-params. From Python, a
**successful** call returned only the OutReport string; **any** C++
`false` return yielded `None` — the out-params were dropped, so the FAIL
report never reached the caller. Reproduced live on both verbs
(AddComponent duplicate-name guard; AddVariable unsupported-type path).
**Fix (game lane, Pass 14):** both verbs re-shaped to `void` +
out-params (`bool& bOutOk` first out). Rebuilt via RunUAT BuildPlugin
(BUILD SUCCESSFUL), DLL installed in TreeWorld, editor restarted, and
re-proven live on the scratch BPs: the duplicate-guard path now returns
`(False, False, "FAIL: component 'TB_TestMesh' already exists in this
Blueprint")` instead of None; verb 1's bad-type path returns `(False,
"FAIL: unsupported VarType 'vector'")`; success paths return `(True,
report)` / `(True, True, report)`. **The source in `plugin/TreeBridge/`
in this repo IS the fixed source** (copied from the proving ground after
the fix verified). **Pack-lane follow-up:** server.py must (a) change
`TB_ADD_VARIABLE_FN` to `add_variable_to_blueprint` (see G2) and (b)
adjust both verbs' result handling for the new tuple contract —
verb 1: `(ok, report)`; verb 2: `(ok, constructs_in_spawn, report)`.

**G3 — DIFFED. Material differences between the pack's clean-room helpers
and the real `p9_lib.py` / `mcp.py` (Razer, `C:\Users\cloud\tree-ue\`):**

1. **`run_py` argument shape — pack is wrong.** The pack's
   `Editor.run_py` calls the discovered tool with `{"code": code}`. The
   real `p9_lib.run_py` calls toolset
   `editor_toolset.toolsets.python_scripting.PythonScriptingTools`, tool
   `execute_python`, with `{"script": {"content": code, "language":
   "Python"}}` — a structured script object, no `code` key. The pack's
   discovery-based tool lookup is its own invention; the original
   hardcodes the exact toolset/tool names above.
2. **`capture` argument shape — pack is wrong.** The pack sends
   `{"outputPath": path}` to CaptureEditorImage and returns the raw tool
   result. The real `p9_lib.capture` sends **no arguments** (`{}`); the
   tool returns the image inline as a base64 `image` content block, and
   the helper decodes it, writes the file itself, and returns
   `{saved, bytes}`. The pack's version would not produce a file.
3. **Error contract — deliberate divergence, flagging not judging.** The
   original `mcp.rpc` never raises: HTTP errors come back as
   `{"http_error": code, "body": ...}` and empty bodies as
   `{"empty": True, "ctype": ...}`; callers inspect dicts. The pack's
   UEClient raises `UEClientError` on unreachable/empty/isError/empty
   content. The pack also unwraps to the JSON-RPC `result` only, where
   the original returns the full envelope (callers use `.get("result")`).
   Behavior-compatible code cannot be written against both contracts
   without knowing which one a helper uses.
4. **SSE handling differs.** Original: parses every `data:` line, returns
   the single parsed event, or `{"events": [...]}` when there are
   several. Pack: takes the last `data:` line only.
5. **Pack-only code with no original counterpart:** `verify.py`
   (`compile_log_scan`, `heightmap_census`) — these are clean-room from
   the registry recipes (L6/D12), not ports; `p9_lib.py` has no such
   functions. `describe_toolsets`/`describe_tools` wrappers likewise have
   no original equivalent (the original's discovery is `mcp.py`'s CLI
   `tools` command writing `tools.json`).
6. **Immaterial:** init handshake matches (protocolVersion 2025-03-26);
   clientInfo name differs ("tree" vs "treebridge-helpers"); the
   original `init()` prints diagnostics.

**G5/G6/G7 — DONE upstream.** BRIDGE-PLUGIN-SPEC.md is now v0.2 (both
verbs PROVEN, Pass 11 addendum in the spike record). Registry A3's proof
and build-order lines are corrected. The Pass 13 registry set was
renumbered K3→**L9**, K4→**L10**, K5→**L11**; a fourth collision the
pack's scan didn't flag (Pass 13's AIvsAI entry, also numbered K6) was
renumbered → **L12**. The one downstream citation (WORLD-LEDGER Pass 13
map entry) now reads L10/L11 with the renumber noted inline.

## Pack-lane resolution — v0.1.1, 2026-12-13 (this section is pack-lane applied)

**G1 — RESOLVED.** The fixed plugin source the game lane copied into
`plugin/TreeBridge/` (uplugin + Build.cs + Public/Private source +
Config/FilterPlugin.ini; Binaries/Intermediate and the `.bak-pass11`
backups excluded) is committed with this release. The source is the
post-wart-fix build: both verbs are `void` + out-params, and the PC_Float
guard is present in `TreeBridgeLibrary.cpp`. The consumer-side
scratch-project load test remains a consumer step, as the game lane noted.

**G2 — RESOLVED.** `server.py`: `TB_ADD_VARIABLE_FN` is now
`add_variable_to_blueprint`; verb 2 stays `add_component_to_blueprint`;
`TB_GET_VARIABLE_TYPE_FN = "get_variable_type"` added and used for verb
1's read-back (replacing the generated-class property walk).

**Tuple contract — APPLIED.** Both tool bodies now unpack the Pass 14
shapes: verb 1 `(ok, report)`, verb 2 `(ok, constructs_in_spawn, report)`.
Failure reports reach the tool result's `report` field on every path —
the duplicate-name guard case is covered by a regression check in
`tests/test_contracts_local.py`.

**G3 — RESOLVED, item by item against the game lane's diff:**
1. `run_py` — now calls the original's hardcoded tool
   (`editor_toolset.toolsets.python_scripting.PythonScriptingTools` /
   `execute_python`) with `{"script": {"content": code, "language":
   "Python"}}`. The pack's discovery route survives only as the explicit
   `Editor.discover_python_tool()` fallback for builds where the recorded
   names differ.
2. `capture` — now sends `{}` to CaptureEditorImage, decodes the inline
   base64 image content block itself (with a JSON-text `"image"` field as
   fallback), writes the file, and returns `{saved, bytes}`.
3. Error contract — `UEClient.rpc()` now mirrors `mcp.py`: full envelope
   returned, never raises; HTTP failures are `{"http_error": code,
   "body": ...}`, empty bodies `{"empty": True, "ctype": ...}`; callers
   use `.get("result")`. **Deliberate divergence, kept and documented**
   (client.py module docstring): the semantic layer (`call_tool`,
   `call_tool_raw`, describe wrappers, `init`) converts those sentinels
   into `UEClientError`, because a pack helper that forgets to inspect an
   envelope would read a failed call as a silent empty success — the
   failure mode this pack exists to prevent. A transport failure before
   any HTTP response (no status exists) is reported as
   `{"http_error": 0, ...}`; the original had no recorded shape for that
   case. Code written against the original's `rpc()` works unchanged.
4. SSE — the transport now parses every `data:` line: one event returns
   that event's dict; several return `{"events": [...]}`.
5. Pack-only code — `verify.py` (`compile_log_scan`, `heightmap_census`)
   and the describe wrappers are now marked PACK-ONLY in their docs.
6. Immaterial items: the init handshake already matched; the clientInfo
   name stays `treebridge-helpers` (the pack identifies itself honestly
   rather than impersonating the proving-ground client `tree`).

**Registry sync (G5/G6/G7 fallout).** `registry/TOOLS-REGISTRY.md`
re-mirrored from upstream; `registry.json` regenerated at pack 0.1.1:
72 entries (70 PROVEN, 1 DESIGNED, 1 SUPERSEDED), **zero duplicate ids**
— L9/L10/L11/L12 carry the renumbered Pass 13 set and K3–K6 are the
original limits again.

**G4 — OPEN by design.** Nothing in this release changes it: the pack
server's editor-backed tools are still verified only to the
`editor_unreachable` path plus local contract tests
(`tests/test_contracts_local.py`, 20 checks, all passing;
`tests/smoke_mcp.py` and `tests/test_helpers_local.py` still pass).
First live-editor end-to-end run remains a proving-ground task.

## Game-lane verification — Pass 19, 2026-12-14 (G4 RESOLVED)

The pack MCP server (v0.1.1 code) was run from the VM against the LIVE
TreeWorld editor (UE 5.9.0-61469031, TreeBridge loaded) over an SSH
local-forward to the editor's loopback MCP port — the pack server and its
helpers are host-agnostic; only the transport was tunneled. First live run
found **three real helper bugs**; all three are fixed in v0.1.2 and the
full tool set was then re-run live, green:

| Pack tool | Live verdict (after fixes) | Evidence |
|---|---|---|
| `tools/list` | PASS | 20 tools listed over stdio |
| `describe_editor_toolsets` | PASS | 144 toolsets enumerated from the live build |
| `describe_editor_toolsets` (one) | PASS | PythonScriptingTools described: name/version/description/tools with schemas |
| `census_actors` | PASS | 38 loaded actors on Lvl_World_WP with labels/classes/locations (matches the proving-ground census exactly) |
| `verify_actor_grounded` | PASS | PlayerStart_Spawn measured: ground gap 62.62 cm (base 1122.0, ground 1059.375) — a correct measurement, returned as data |
| `scan_compile_log` | PASS | The live editor's current log: ok, 0 material-compile failures |

The three bugs the live run caught (each is also a contract test now):

1. **`Editor.run_py` never parsed the real result envelope.** UE 5.9's
   `execute_python` result carries the script's return under
   `returnValue` (a JSON string); run_py only knew a `value` key, so it
   returned the raw envelope and every run_py consumer (census, grounded,
   both TreeBridge verb tools) silently broke against a real editor.
2. **Discovery wrappers guessed the wrong meta-tool shapes.**
   `describe_toolsets()` called `describe_toolsets {}` — the real server
   requires a non-empty `toolset_names` array there, and enumeration is a
   separate meta-tool, `list_toolsets {}` (which returns PLAIN TEXT
   bullets, not JSON). `describe_tools(name)` called
   `describe_tools {toolset_name}` — the real `describe_tools` takes
   `tool_names` and describes tools, not toolsets. Fixed:
   enumeration via `list_toolsets` (names parsed from the bullets);
   per-toolset description via
   `describe_toolsets {toolset_names: [name], include_schemas: true}`,
   unwrapped to that toolset's entry.
3. **`verify_actor_grounded`'s snippet used a non-existent enum name.**
   `unreal.EDrawDebugTrace` is not in the 5.9 Python bindings (the snippet
   died on it live); the enum is `unreal.DrawDebugTrace`.

Not exercised live, by the pass brief: the two TreeBridge verb tools
(`treebridge_add_variable`, `treebridge_add_component`) — they edit
Blueprints, and G4's scope was the read-back tools. The verbs themselves
were proven upstream in Pass 14; their shared run_py path is the one
bug 1 fixed, and their tuple handling is covered by the local contract
tests. A live verb call through the pack server is the natural next
proving step, on a scratch Blueprint.

## Game-lane verification — Pass 20, 2026-12-14 (TreeBridge verbs live through the pack server)

The step named at the end of the Pass 19 section is done: the two TreeBridge
verb tools were exercised **live, through the pack MCP server** (v0.1.2 code,
run from the VM over an SSH local-forward to the editor's loopback MCP port),
against a scratch Blueprint only (`/Game/Scratch/BP_P20VerbScratch`, parent
Actor, created and deleted via the helpers' direct client — the pack has no
create/delete tool; every verb call and read-back below went through the pack
server session). Editor: TreeWorld, UE 5.9.0-61469031, TreeBridge loaded.

| Pack tool | Live verdict | Evidence |
|---|---|---|
| `treebridge_add_variable` (int) | PASS | ok:true, verifiedType IntProperty = expected; report "verified=true bp_status=3" |
| `treebridge_add_variable` (float) | PASS | ok:true, verifiedType FloatProperty — the operation whose raw-Python route hard-crashes this build (registry A1) |
| `treebridge_add_variable` (bool) | PASS | ok:true, verifiedType BoolProperty |
| `treebridge_add_variable` (duplicate name) | PASS (correct failure) | ok:false, report "FAIL: AddMemberVariable returned false for 'P20TestInt'" — the FAIL report reaches the caller (the Pass 14 wart fix holds end-to-end through the pack) |
| `treebridge_add_variable` (type "vector") | PASS (correct refusal) | ok:false, error "unsupported_type" (pack-side guard, matches the tool's documented v0.1 scope) |
| `treebridge_add_component` (root StaticMeshComponent) | PASS | ok:true, constructsInSpawn:true, node_verified=true |
| `treebridge_add_component` (child SceneComponent under it) | PASS | ok:true, constructsInSpawn:true |
| `treebridge_add_component` (duplicate name) | PASS (correct failure) | ok:false, report "FAIL: component 'P20TestMesh' already exists in this Blueprint", constructsInSpawn:false |

Teardown: scratch Blueprint deleted through the helpers' client and verified
absent (`does_asset_exist` false). **No pack bugs found; no code changed; no
version bump.** One cosmetic note, not a defect: on the duplicate-variable
failure the result's `verifiedType` still reports the pre-existing variable's
type (the read-back is honest — the variable does exist — and `ok` is false
with the FAIL report attached, so the contract holds).

With this, every implemented pack tool has now been exercised live against a
real editor: read-back tools in Pass 19 (G4), the two Blueprint-editing verbs
here. Remaining stubs (verbs 3–15) stay DESIGNED until built and proven on the
proving ground, per the iteration protocol.
