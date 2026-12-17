"""xod-unreal-mcp — the Xod Unreal Pack MCP server.

Exposes the TreeBridge verb surface (BRIDGE-PLUGIN-SPEC.md §b/§c) plus the
verified helper-library checks as first-class MCP tools, so Xod — or any
MCP-capable agent — can drive Unreal Editor with the pack's contract:

    EVERY result is a JSON object whose first field is `ok`, carrying the
    read-back values used for the assert. Errors are {ok:false, error, context}.
    No tool returns a bare "success".

Transport: this server is a stdio MCP server. Under the hood it talks to the
editor's own MCP server (loopback HTTP, UE_MCP_URL, default
http://127.0.0.1:8123/mcp) through treebridge_helpers.

Tool status (kept honest, per-tool):
- IMPLEMENTED: full logic written. Editor-backed tools need a live editor with
  the TreeBridge plugin loaded; without one they return
  {ok:false, error:"editor_unreachable", ...} — a data answer, not a crash.
- STUB: signature + spec reference only; returns
  {ok:false, error:"not_implemented", status:"DESIGNED", ...} until the verb
  is built and proven on the proving ground (registry-driven, see
  docs/ITERATION-PROTOCOL.md).

TreeBridge tuple contract (Pass 14, registry A1/A2): both plugin verbs are
`void` + out-params in C++ because UE's Python glue drops out-params on bool
returns. Verb 1 returns (ok, report); verb 2 returns
(ok, constructs_in_spawn, report) — on EVERY path, failures included, so a
FAIL report always reaches the caller. The tool bodies below unpack exactly
that.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

# The helpers package ships in this repo (../helpers). Make it importable in a
# source checkout; an installed environment resolves it via pyproject deps.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "helpers"))

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

UE_MCP_URL = os.environ.get("UE_MCP_URL", "http://127.0.0.1:8123/mcp")
UE_MCP_TIMEOUT = float(os.environ.get("UE_MCP_TIMEOUT", "120"))

# In-editor Python entry points of the TreeBridge plugin library
# (unreal.TreeBridgeLibrary.*). All three confirmed against the plugin source
# and by live-editor probe in Pass 14 (docs/SYNC-GAPS.md G2 — the earlier
# "safe_add_variable" guess for verb 1 does not exist).
TB_ADD_COMPONENT_FN = "add_component_to_blueprint"
TB_ADD_VARIABLE_FN = "add_variable_to_blueprint"
TB_GET_VARIABLE_TYPE_FN = "get_variable_type"

def _make_server() -> Server:
    return Server(
        "xod-unreal-mcp",
        version="0.1.1",
        on_list_tools=_on_list_tools,
        on_call_tool=_on_call_tool,
    )


# ---------------------------------------------------------------------------
# plumbing
# ---------------------------------------------------------------------------

def _editor():
    from treebridge_helpers import Editor, UEClient

    client = UEClient(UE_MCP_URL, timeout=UE_MCP_TIMEOUT)
    client.init()
    return Editor(client)


def _guard(fn) -> dict:
    """Run an editor-backed tool body; translate failures into the ok-contract."""
    from treebridge_helpers import UEClientError

    try:
        return fn()
    except UEClientError as e:
        msg = str(e)
        kind = "editor_unreachable" if "unreachable" in msg else "editor_error"
        return {"ok": False, "error": kind, "context": msg}
    except Exception as e:  # never leak a stack trace as a tool result
        return {"ok": False, "error": "internal_error", "context": f"{type(e).__name__}: {e}"}


def _stub(verb_no: int, name: str, summary: str) -> dict:
    return {
        "ok": False,
        "error": "not_implemented",
        "status": "DESIGNED",
        "tool": name,
        "spec": f"BRIDGE-PLUGIN-SPEC.md (b) verb {verb_no}",
        "summary": summary,
        "note": "Stub. Earns implementation when the verb is built and PROVEN on the proving ground; see docs/ITERATION-PROTOCOL.md.",
    }


# ---------------------------------------------------------------------------
# implemented tool bodies
# ---------------------------------------------------------------------------

_TYPE_TO_PROPERTY = {"int": "IntProperty", "float": "FloatProperty", "bool": "BoolProperty"}


def tool_add_variable(args: dict) -> dict:
    bp, name, vtype = args["blueprint_path"], args["name"], args["type"]
    if vtype not in _TYPE_TO_PROPERTY:
        return {"ok": False, "error": "unsupported_type",
                "context": f"type must be one of {sorted(_TYPE_TO_PROPERTY)} in v0.1 (spec verb 1 also lists string/vector; unproven)"}

    def body():
        ed = _editor()
        code = f"""
import json, unreal
bp = unreal.load_asset({bp!r})
res = unreal.TreeBridgeLibrary.{TB_ADD_VARIABLE_FN}(bp, {name!r}, {vtype!r})
# Tuple contract (Pass 14): the verb is void + out-params in C++, so Python
# receives (ok, report) on EVERY path, failures included.
ok, report = bool(res[0]), res[1]
verified_type = unreal.TreeBridgeLibrary.{TB_GET_VARIABLE_TYPE_FN}(bp, {name!r}) or None
json.dumps({{"verb_ok": ok, "report": report, "verified_type": verified_type}})
"""
        out = ed.run_py(code)
        expected = _TYPE_TO_PROPERTY[vtype]
        verified = out.get("verified_type") == expected
        return {
            "ok": bool(out.get("verb_ok")) and verified,
            "blueprint": bp,
            "variable": name,
            "verifiedType": out.get("verified_type"),
            "expectedType": expected,
            "report": out.get("report"),
            "note": "verifiedType comes from the plugin's own get_variable_type read-back of the compiled class, per the pack contract (registry A1).",
        }

    return _guard(body)


def tool_add_component(args: dict) -> dict:
    bp = args["blueprint_path"]
    comp_class = args["component_class_path"]
    name = args["name"]
    parent = args.get("parent_name", "")

    def body():
        ed = _editor()
        code = f"""
import json, unreal
bp = unreal.load_asset({bp!r})
res = unreal.TreeBridgeLibrary.{TB_ADD_COMPONENT_FN}(bp, {comp_class!r}, {name!r}, {parent!r})
# Tuple contract (Pass 14): the verb is void + out-params in C++, so Python
# receives (ok, constructs_in_spawn, report) on EVERY path, failures
# included — the duplicate-name guard's FAIL report arrives here, not None.
ok, constructs, report = bool(res[0]), bool(res[1]), res[2]
json.dumps({{"verb_ok": ok, "constructs_in_spawn": constructs, "report": report}})
"""
        out = ed.run_py(code)
        constructs = out.get("constructs_in_spawn")
        return {
            "ok": bool(out.get("verb_ok")) and constructs is True,
            "blueprint": bp,
            "component": name,
            "constructsInSpawn": constructs,
            "report": out.get("report"),
            "note": "Construct-verify is the point of this verb (registry A2): an add that compiles but does not construct is a failure.",
        }

    return _guard(body)


def tool_verify_grounded(args: dict) -> dict:
    def body():
        from treebridge_helpers.verify import verify_actor_grounded

        return verify_actor_grounded(_editor(), args["label"], float(args.get("tolerance_cm", 5.0)))

    return _guard(body)


def tool_census(args: dict) -> dict:
    def body():
        from treebridge_helpers.verify import census_actors

        return census_actors(_editor(), args.get("class_filter", ""), args.get("label_filter", ""))

    return _guard(body)


def tool_scan_compile_log(args: dict) -> dict:
    from treebridge_helpers.verify import compile_log_scan, find_latest_editor_log

    path = args.get("log_path")
    if not path:
        project_dir = args.get("project_dir")
        if not project_dir:
            return {"ok": False, "error": "missing_argument",
                    "context": "pass log_path, or project_dir to scan its newest Saved/Logs/*.log"}
        path = find_latest_editor_log(project_dir)
        if not path:
            return {"ok": False, "error": "no_log_found", "context": f"no Saved/Logs/*.log under {project_dir}"}
    try:
        return compile_log_scan(path)
    except OSError as e:
        return {"ok": False, "error": "log_unreadable", "context": str(e)}


def tool_describe_toolsets(args: dict) -> dict:
    def body():
        ed = _editor()
        if args.get("toolset_name"):
            return {"ok": True, **ed.client.describe_tools(args["toolset_name"])}
        return {"ok": True, **ed.client.describe_toolsets()}

    return _guard(body)


# ---------------------------------------------------------------------------
# host recovery tools (Pass 27) — Windows-host operations, on-demand only.
# Implemented in host_tools.py; on a non-Windows host they return
# ok:false / windows_host_required (the contract the tests pin).
# ---------------------------------------------------------------------------

from . import host_tools as _ht  # noqa: E402


def tool_window_inventory(args: dict) -> dict:
    return _guard(lambda: _ht.desktop_window_inventory(
        only_visible=bool(args.get("only_visible", True)),
        title_contains=str(args.get("title_contains", "")),
        pid=int(args.get("pid", 0) or 0)))


def tool_dialog_dismiss(args: dict) -> dict:
    return _guard(lambda: _ht.dialog_dismiss(
        title_contains=str(args.get("title_contains", "")),
        pid=int(args.get("pid", 0) or 0),
        button_text=str(args.get("button_text", ""))))


def tool_desktop_screenshot(args: dict) -> dict:
    return _guard(lambda: _ht.desktop_screenshot(path=str(args.get("path", ""))))


def tool_editor_state(args: dict) -> dict:
    return _guard(lambda: _ht.editor_state(
        mcp_url=str(args.get("mcp_url") or UE_MCP_URL),
        ping_timeout_s=float(args.get("ping_timeout_s", 10.0) or 10.0)))


def tool_editor_recover(args: dict) -> dict:
    kw = {}
    if args.get("project_path"):
        kw["project_path"] = str(args["project_path"])
    if args.get("editor_exe"):
        kw["editor_exe"] = str(args["editor_exe"])
    if args.get("wait_s"):
        kw["wait_s"] = float(args["wait_s"])
    return _guard(lambda: _ht.editor_recover(**kw))


def tool_crash_diagnose(args: dict) -> dict:
    kw = {}
    if args.get("project_path"):
        kw["project_path"] = str(args["project_path"])
    return _guard(lambda: _ht.crash_diagnose(**kw))


def tool_desktop_text_entry(args: dict) -> dict:
    return _guard(lambda: _ht.desktop_text_entry(
        text=str(args.get("text", "")),
        title_contains=str(args.get("title_contains", "")),
        pid=int(args.get("pid", 0) or 0),
        method=str(args.get("method", "auto"))))


# ---------------------------------------------------------------------------
# tool registry
# ---------------------------------------------------------------------------

def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required}


_S = {"type": "string"}
_N = {"type": "number"}

TOOLS: list[types.Tool] = [
    types.Tool(
        name="treebridge_add_variable",
        description="[IMPLEMENTED — TreeBridge verb 1, PROVEN upstream (registry A1)] Add a member variable (int/float/bool) to a Blueprint via the TreeBridge C++ verb, which compiles and reads the property class back. This is the operation whose Python route hard-crashes the editor (PinCategory 'real'). Result carries verifiedType; ok is true only when the read-back matches.",
        inputSchema=_schema({"blueprint_path": _S, "name": _S, "type": _S}, ["blueprint_path", "name", "type"]),
    ),
    types.Tool(
        name="treebridge_add_component",
        description="[IMPLEMENTED — TreeBridge verb 2, PROVEN upstream (registry A2)] Add a component to a Blueprint's SCS tree via C++ and prove it CONSTRUCTS in a spawn test. Result carries constructsInSpawn; an add that compiles but does not construct returns ok:false.",
        inputSchema=_schema({"blueprint_path": _S, "component_class_path": _S, "name": _S, "parent_name": _S}, ["blueprint_path", "component_class_path", "name"]),
    ),
    types.Tool(
        name="verify_actor_grounded",
        description="[IMPLEMENTED — helper library, route PROVEN upstream (registry D1)] Line-trace below a placed actor and report the gap between its bounds base and the ground. Catches floating/sunken placements that guessed-Z placement produces.",
        inputSchema=_schema({"label": _S, "tolerance_cm": _N}, ["label"]),
    ),
    types.Tool(
        name="census_actors",
        description="[IMPLEMENTED — helper library] Census of LOADED editor actors (label, class, location), optionally filtered. Caveat carried in the result: unloaded World Partition cells are invisible to this census (registry D10).",
        inputSchema=_schema({"class_filter": _S, "label_filter": _S}, []),
    ),
    types.Tool(
        name="scan_compile_log",
        description="[IMPLEMENTED — local, no editor needed. Rule PROVEN upstream (registry L6)] Scan an editor log for 'Failed to compile' material failures. A cross-project copy is done when this returns ok:true on the NEW session's log, not when file counts match.",
        inputSchema=_schema({"log_path": _S, "project_dir": _S}, []),
    ),
    types.Tool(
        name="describe_editor_toolsets",
        description="[IMPLEMENTED — helper library (registry B2)] Enumerate what the connected editor build's MCP server actually exposes (toolsets, or tools within one toolset). Never assume the surface; describe it.",
        inputSchema=_schema({"toolset_name": _S}, []),
    ),
    types.Tool(
        name="desktop_window_inventory",
        description="[IMPLEMENTED — host tool, Pass 27 (registry L71)] List top-level windows on the Windows host desktop (hwnd, title, class, pid, visibility, rect). The first move when something may be blocking the editor: a process list does not prove what is on the desktop. Windows host only; on-demand, no background watching.",
        inputSchema=_schema({"only_visible": {"type": "boolean"}, "title_contains": _S, "pid": _N}, []),
    ),
    types.Tool(
        name="dialog_dismiss",
        description="[IMPLEMENTED — host tool, Pass 27 (registry L72)] Dismiss modal dialogs that block MCP calls (Blueprint compile-error popups, crash reporters, Restore Packages): BM_CLICK on a real button first, WM_CLOSE fallback, dismissal verified by re-inventory. Windows host only.",
        inputSchema=_schema({"title_contains": _S, "pid": _N, "button_text": _S}, []),
    ),
    types.Tool(
        name="desktop_screenshot",
        description="[IMPLEMENTED — host tool, Pass 27 (registry L73)] Capture the host's full virtual-screen desktop to a PNG. The proof route for Slate/UMG (menus, dialogs): the editor `shot` command renders the scene target WITHOUT the UI overlay. Windows host only.",
        inputSchema=_schema({"path": _S}, []),
    ),
    types.Tool(
        name="editor_state",
        description="[IMPLEMENTED — host tool, Pass 27 (registry L74)] One-call editor health: process list (pid/start/responding/RAM), whether the MCP endpoint actually answers (bounded ping so a wedged editor cannot hang the caller), current level when reachable, GPU line, and a verdict (healthy / wedged_or_starting / editor_not_running). Windows host only.",
        inputSchema=_schema({"ping_timeout_s": _N, "mcp_url": _S}, []),
    ),
    types.Tool(
        name="editor_recover",
        description="[IMPLEMENTED — host tool, Pass 27 (registry L75)] The proven recovery sequence (L46/L51/L67): inventory, dismiss crash reporter, taskkill a wedged editor, move Saved/Autosaves aside, relaunch the editor VISIBLE (never hidden), poll MCP until it answers. One cycle, honest failure if MCP stays down. Windows host only.",
        inputSchema=_schema({"project_path": _S, "editor_exe": _S, "wait_s": _N}, []),
    ),
    types.Tool(
        name="crash_diagnose",
        description="[IMPLEMENTED — host tool, Pass 27 (registry L76)] Mine the newest Saved/Crashes folder (crash type, error message, callstack head, minidump), the latest editor log tail (nvlddmkm / GPU device-removed / fatal / infinite-loop hits), and return a structured diagnosis with plain-language summary. Evidence only; changes nothing. Windows host only.",
        inputSchema=_schema({"project_path": _S}, []),
    ),
    types.Tool(
        name="desktop_text_entry",
        description="[IMPLEMENTED — host tool, Pass 34 (registry L99)] Enter text into a desktop field on the Windows host and read it back. The caller focuses the field first (mouse click); the tool foregrounds the target window (by title_contains or pid; default = foreground window), enters the text, and verifies it landed by scanning the window's UIA fields. Routes (Pass 34 Notepad staging, all in the interactive session): sendinput = user32 SendInput KEYEVENTF_UNICODE (PRIMARY — the old 'keyboard does not reach desktop apps' verdict was a session artifact), uia_value = ValuePattern.SetValue on the focused element, clipboard_paste = Set-Clipboard + right-click + Invoke 'Paste'. method='auto' tries them in that order. First real use: typing 'Ka-52' into the Epic Launcher's Fab search. Windows host only; on-demand, no background watching.",
        inputSchema=_schema({"text": _S, "title_contains": _S, "pid": _N, "method": _S}, ["text"]),
    ),
]

_STUB_DEFS = [
    (3, "treebridge_set_variable_default", "Set a Blueprint variable's CDO default and read it back (productizes the child-class CDO pattern, registry B7)."),
    (4, "treebridge_set_object_property", "Set a typed object-reference property (mesh/anim/material) in C++; the DSL's object-ref literals resolve to null (registry K-wall 4)."),
    (5, "treebridge_get_blueprint_summary", "Error-tolerant Blueprint census (variables, components with construct status, functions, parent) that does not choke on graph errors the DSL Read fails on."),
    (6, "treebridge_compile_blueprint_and_report", "Compile a Blueprint and return errors/warnings as data."),
    (7, "treebridge_spawn_grounded", "Spawn an actor/mesh trace-grounded at (X, Y) with the ground gap asserted (registry D1 productized)."),
    (8, "treebridge_pin_cells_for_area", "Pin/load World Partition actors by bounds box or label substring — no GUID gymnastics (registry B3/B4 productized)."),
    (9, "treebridge_line_trace", "Line trace returning a plain data struct (hit, location, normal, distance, actor) — no export-text parsing (registry D1)."),
    (10, "treebridge_spawn_physics_prop", "Spawn a physics prop via the Blueprint-instance route that actually simulates in World Partition PIE (registry D4 productized)."),
    (11, "treebridge_save_and_verify", "Save all dirty packages and verify the dirty list reads back empty before any PIE proof (registry K-wall 11)."),
    (12, "treebridge_capture_at", "Set a camera pose, capture, and assert the output file's byte count (registry B1/G4 semantics)."),
    (13, "treebridge_census_actors", "C++ census verb (editor or PIE) returning labels/classes/locations as JSON. The helper-library census_actors tool covers the editor route today."),
    (14, "treebridge_assert_actor", "Assert an actor exists at an expected position within tolerance; returns the actual position."),
    (15, "treebridge_set_hero_skin", "Set a hero Blueprint's mesh + anim class on the CDO and verify from disk after restart (the Pass 7 skin route, productized)."),
]

for _no, _name, _summary in _STUB_DEFS:
    TOOLS.append(types.Tool(
        name=_name,
        description=f"[STUB — TreeBridge verb {_no}, DESIGNED upstream (BRIDGE-PLUGIN-SPEC.md (b))] {_summary} Calling it returns ok:false / not_implemented until the verb is proven on the proving ground.",
        inputSchema=_schema({}, []),
    ))

TOOLS.append(types.Tool(
    name="treebridge_spawn_actor",
    description="[STUB — spec wall-table verb (wall 6), not in the v1 list of 15] Deferred spawn with finish + verify; Python exposes no begin/finish deferred spawn pair.",
    inputSchema=_schema({}, []),
))

_IMPLEMENTED = {
    "treebridge_add_variable": tool_add_variable,
    "treebridge_add_component": tool_add_component,
    "verify_actor_grounded": tool_verify_grounded,
    "census_actors": tool_census,
    "scan_compile_log": tool_scan_compile_log,
    "describe_editor_toolsets": tool_describe_toolsets,
    "desktop_window_inventory": tool_window_inventory,
    "dialog_dismiss": tool_dialog_dismiss,
    "desktop_screenshot": tool_desktop_screenshot,
    "editor_state": tool_editor_state,
    "editor_recover": tool_editor_recover,
    "crash_diagnose": tool_crash_diagnose,
    "desktop_text_entry": tool_desktop_text_entry,
}
_STUB_MAP = {name: (no, summary) for no, name, summary in _STUB_DEFS}
_STUB_MAP["treebridge_spawn_actor"] = (0, "Deferred spawn with finish + verify (spec wall 6).")


# ---------------------------------------------------------------------------
# MCP wiring
# ---------------------------------------------------------------------------

async def _on_list_tools(ctx, params) -> types.ListToolsResult:
    return types.ListToolsResult(tools=TOOLS)


async def _on_call_tool(ctx, params) -> types.CallToolResult:
    name = params.name
    args = params.arguments or {}
    if name in _IMPLEMENTED:
        result = await asyncio.to_thread(_IMPLEMENTED[name], args)
    elif name in _STUB_MAP:
        no, summary = _STUB_MAP[name]
        result = _stub(no, name, summary)
    else:
        result = {"ok": False, "error": "unknown_tool", "context": name}
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(result, indent=2))],
        isError=False,
    )


async def _main() -> None:
    srv = _make_server()
    async with stdio_server() as (read, write):
        await srv.run(read, write, srv.create_initialization_options())


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
