# treebridge-helpers

Verified Python helpers for driving Unreal Editor (5.9) through its built-in MCP
server. This is the packaged form of the helper library seeded on the TreeWorld
proving ground as `p9_lib.py` + `mcp.py` (upstream registry entries **B1/B2** in
`../registry/TOOLS-REGISTRY.md`).

**The contract:** every helper reads back and asserts. A helper that cannot
verify its work raises `UEClientError` instead of returning a plausible-looking
empty result — silent success is the dominant agent failure mode in this stack.

## Contents

| Module | What it is | Registry |
|---|---|---|
| `client.py` | Raw JSON-RPC client for the editor MCP server: `initialize` handshake, `call_tool` meta-tool dispatch, `describe_toolsets`/`describe_tools` discovery. Transport never raises (full-envelope `rpc()`, `{"http_error": …}` / `{"empty": True}` sentinels, per-line SSE parsing — the original `mcp.py` contract); the semantic layer raises `UEClientError` on those sentinels (documented divergence, in the module docstring). Empty content = failure. | B2 |
| `editor.py` | `call()` toolset dispatch, `run_py()` in-editor Python with JSON result parsing (last-expression contract, no `time.sleep` inside) using the original's hardcoded tool (`PythonScriptingTools.execute_python`, structured `{"script": {...}}` argument; discovery kept as fallback), `capture()` viewport capture: sends `{}`, decodes the inline base64 image, writes the file, returns `{saved, bytes}`. | B1, H4, G4 |
| `verify.py` | `verify_actor_grounded` (trace-grounded placement check, D1), `census_actors` (loaded-actor census with the D10 caveat), `compile_log_scan` (the L6 zero-"Failed to compile" rule), `find_latest_editor_log`, `heightmap_census` (D8 cliff census for generated terrain). | D1, D8, D10, L6 |

## Usage

```python
from treebridge_helpers import UEClient, Editor
from treebridge_helpers.verify import verify_actor_grounded, compile_log_scan

client = UEClient("http://127.0.0.1:8123/mcp")  # the editor's MCP endpoint
client.init()
editor = Editor(client)

print(verify_actor_grounded(editor, "P8_NPC_Street_Civ"))
print(compile_log_scan("C:/path/to/project/Saved/Logs/TreeWorld.log"))
```

## Sync status

The original `p9_lib.py` / `mcp.py` live on the proving-ground machine
(`C:\Users\cloud\tree-ue\`). The game lane diffed them against this package
in Pass 14 (`../docs/SYNC-GAPS.md` G3) and the material differences —
`run_py`/`capture` argument shapes, the `rpc` envelope contract, SSE
handling — are corrected as of pack 0.1.1. Pieces with no original
counterpart (`verify.py`'s local helpers, the describe wrappers) are marked
PACK-ONLY in their modules. Nothing here is claimed live-verified beyond
what the registry records; the pack server's first live-editor end-to-end
run remains open (SYNC-GAPS G4).
