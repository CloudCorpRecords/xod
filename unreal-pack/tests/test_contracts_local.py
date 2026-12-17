#!/usr/bin/env python3
"""Contract tests for the Pass 14 sync fixes (pack 0.1.1). No editor needed.

Covers:
1. G3.1 — Editor.run_py calls PythonScriptingTools.execute_python with the
   structured {"script": {"content", "language": "Python"}} argument.
2. G3.2 — Editor.capture sends {} and decodes the inline base64 image block
   itself, returning {saved, bytes} with the file actually written.
3. G3.3/G3.4 — UEClient transport mirrors the proving-ground mcp.py:
   rpc() never raises; HTTP errors -> {"http_error": ...}; empty bodies ->
   {"empty": True}; SSE single event -> the event, multiple -> {"events"}.
   The semantic layer (call_tool) converts sentinels into UEClientError —
   the pack's documented divergence.
4. G2 + tuple contract — the server's verb-1 snippet calls
   add_variable_to_blueprint (NOT safe_add_variable) and get_variable_type;
   verb-2's snippet unpacks (ok, constructs_in_spawn, report); failure-path
   results carry the FAIL report through to the tool result.

Run with the pack venv:  .venv/bin/python tests/test_contracts_local.py
"""
import asyncio
import base64
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "helpers"))
sys.path.insert(0, os.path.join(ROOT, "mcp-server", "src"))

from treebridge_helpers.client import UEClient, UEClientError
from treebridge_helpers.editor import Editor

FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


# ---------------------------------------------------------------------------
# Fake editor-side client for Editor tests
# ---------------------------------------------------------------------------

class FakeClient:
    def __init__(self, raw_result=None):
        self.calls = []
        self.raw_result = raw_result

    def call_tool(self, toolset, tool, args):
        self.calls.append((toolset, tool, args))
        return {"value": json.dumps({"echo": True})}

    def call_tool_raw(self, toolset, tool, args):
        self.calls.append((toolset, tool, args))
        return self.raw_result


def test_run_py_shape():
    fc = FakeClient()
    ed = Editor(fc)
    ed.run_py("x = 1\njson.dumps({'a': 1})")
    toolset, tool, args = fc.calls[-1]
    check("run_py toolset", toolset == "editor_toolset.toolsets.python_scripting.PythonScriptingTools", toolset)
    check("run_py tool", tool == "execute_python", tool)
    check("run_py args shape",
          args == {"script": {"content": "x = 1\njson.dumps({'a': 1})", "language": "Python"}},
          json.dumps(args))


def test_capture_shape():
    payload = b"\x89PNG\r\n\x1a\nfake-image-bytes"
    raw = {"content": [{"type": "image", "data": base64.b64encode(payload).decode(), "mimeType": "image/png"}]}
    fc = FakeClient(raw_result=raw)
    ed = Editor(fc)
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "cap.png")
        out = ed.capture(path)
        toolset, tool, args = fc.calls[-1]
        check("capture sends {}", args == {}, json.dumps(args))
        check("capture result", out == {"saved": path, "bytes": len(payload)}, json.dumps(out))
        with open(path, "rb") as f:
            check("capture file bytes", f.read() == payload)


# ---------------------------------------------------------------------------
# Real HTTP transport tests against a stub server
# ---------------------------------------------------------------------------

class StubHandler(BaseHTTPRequestHandler):
    mode = "ok"
    payload = b""

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        if self.mode == "http500":
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"boom")
        elif self.mode == "empty":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
        elif self.mode == "sse_multi":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"event: message\ndata: {\"a\": 1}\n\ndata: {\"b\": 2}\n\n")
        elif self.mode == "sse_one":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"event: message\ndata: {\"jsonrpc\": \"2.0\", \"id\": 1, \"result\": {\"x\": 9}}\n\n")
        else:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(self.payload)

    def log_message(self, *a):
        pass


def serve(mode, payload=b""):
    StubHandler.mode = mode
    StubHandler.payload = payload
    httpd = HTTPServer(("127.0.0.1", 0), StubHandler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/mcp"


def test_transport():
    # HTTP error -> sentinel dict, no raise.
    httpd, url = serve("http500")
    try:
        out = UEClient(url, timeout=5).rpc("initialize", {})
        check("rpc http_error sentinel", out.get("http_error") == 500 and "boom" in out.get("body", ""), json.dumps(out))
    finally:
        httpd.shutdown()

    # Empty body -> {"empty": True}.
    httpd, url = serve("empty")
    try:
        out = UEClient(url, timeout=5).rpc("initialize", {})
        check("rpc empty sentinel", out.get("empty") is True, json.dumps(out))
    finally:
        httpd.shutdown()

    # SSE: multiple events -> {"events": [...]}; single -> the event itself.
    httpd, url = serve("sse_multi")
    try:
        out = UEClient(url, timeout=5).rpc("initialize", {})
        check("rpc sse multi", out.get("events") == [{"a": 1}, {"b": 2}], json.dumps(out))
    finally:
        httpd.shutdown()
    httpd, url = serve("sse_one")
    try:
        out = UEClient(url, timeout=5).rpc("initialize", {})
        check("rpc sse single", out.get("result") == {"x": 9}, json.dumps(out))
    finally:
        httpd.shutdown()

    # Semantic layer converts sentinels to UEClientError (documented divergence).
    httpd, url = serve("http500")
    try:
        try:
            UEClient(url, timeout=5).call_tool("Some.Toolset", "SomeTool", {})
            check("call_tool raises on http_error", False)
        except UEClientError:
            check("call_tool raises on http_error", True)
    finally:
        httpd.shutdown()

    # Unreachable editor -> rpc sentinel (no raise), call_tool raises with
    # "unreachable" in the message (the MCP server maps that to
    # editor_unreachable).
    dead = UEClient("http://127.0.0.1:1/mcp", timeout=2)
    out = dead.rpc("initialize", {})
    check("rpc unreachable sentinel", out.get("http_error") == 0, json.dumps(out))
    try:
        dead.call_tool("Some.Toolset", "SomeTool", {})
        check("call_tool unreachable raises", False)
    except UEClientError as e:
        check("call_tool unreachable raises", "unreachable" in str(e), str(e))


# ---------------------------------------------------------------------------
# Server-side verb contract tests (fake editor injected)
# ---------------------------------------------------------------------------

class FakeEditor:
    def __init__(self, canned):
        self.canned = canned
        self.code = None

    def run_py(self, code):
        self.code = code
        return self.canned


def test_server_verbs():
    import xod_unreal_mcp.server as server

    # Verb 1 success path: (ok, report) tuple + get_variable_type read-back.
    fake = FakeEditor({"verb_ok": True, "report": "OK: added", "verified_type": "IntProperty"})
    server._editor = lambda: fake
    r = server.tool_add_variable({"blueprint_path": "/Game/BP_X", "name": "Score", "type": "int"})
    check("verb1 fn name", "add_variable_to_blueprint" in fake.code and "safe_add_variable" not in fake.code)
    check("verb1 uses get_variable_type", "get_variable_type" in fake.code)
    check("verb1 success", r["ok"] is True and r["verifiedType"] == "IntProperty" and r["report"] == "OK: added", json.dumps(r))

    # Verb 1 failure path: the FAIL report must reach the caller (the wart fix).
    fake = FakeEditor({"verb_ok": False, "report": "FAIL: unsupported VarType 'vector'", "verified_type": None})
    server._editor = lambda: fake
    r = server.tool_add_variable({"blueprint_path": "/Game/BP_X", "name": "V", "type": "int"})
    check("verb1 failure carries report", r["ok"] is False and "FAIL" in (r["report"] or ""), json.dumps(r))

    # Verb 2 success path: (ok, constructs_in_spawn, report).
    fake = FakeEditor({"verb_ok": True, "constructs_in_spawn": True, "report": "OK: constructed"})
    server._editor = lambda: fake
    r = server.tool_add_component({"blueprint_path": "/Game/BP_X", "component_class_path": "/Script/Engine.StaticMeshComponent", "name": "M", "parent_name": ""})
    check("verb2 fn name", "add_component_to_blueprint" in fake.code)
    check("verb2 success", r["ok"] is True and r["constructsInSpawn"] is True and r["report"] == "OK: constructed", json.dumps(r))

    # Verb 2 duplicate-guard path: previously returned None end-to-end; now
    # the FAIL report and constructs=False must surface.
    fake = FakeEditor({"verb_ok": False, "constructs_in_spawn": False,
                        "report": "FAIL: component 'TB_TestMesh' already exists in this Blueprint"})
    server._editor = lambda: fake
    r = server.tool_add_component({"blueprint_path": "/Game/BP_X", "component_class_path": "/Script/Engine.StaticMeshComponent", "name": "TB_TestMesh"})
    check("verb2 failure carries report", r["ok"] is False and r["constructsInSpawn"] is False and "already exists" in (r["report"] or ""), json.dumps(r))


def test_run_py_return_value_shape():
    # G4 live-verified (UE 5.9, 2026-12-14): execute_python's unwrapped
    # result carries the script return under "returnValue" (a JSON string),
    # NOT "value". run_py must parse it, or every consumer gets the raw
    # envelope back and silently breaks.
    class RVClient(FakeClient):
        def call_tool(self, toolset, tool, args):
            self.calls.append((toolset, tool, args))
            return {"returnValue": json.dumps({"echo": "live"})}

    ed = Editor(RVClient())
    out = ed.run_py("json.dumps({'echo': 'live'})")
    check("run_py parses returnValue envelope", out == {"echo": "live"}, json.dumps(out))


def test_describe_shapes():
    # G4 live-verified meta-tool shapes (UE 5.9): list_toolsets {} returns
    # PLAIN TEXT bullets; describe_toolsets {toolset_names, include_schemas}
    # returns {"toolsets": {name: {..., "tools": [...]}}}.
    client = UEClient("http://127.0.0.1:1/mcp")

    def fake_rpc_factory(responses):
        def fake_rpc(method, params=None):
            name = (params or {}).get("name")
            return responses[name]
        return fake_rpc

    list_env = {"result": {"content": [{"type": "text", "text":
        "- editor_toolset.toolsets.python_scripting.PythonScriptingTools: Runs Python\n"
        "- EditorToolset.EditorAppToolset: Editor app\n"}]}}
    desc_env = {"result": {"content": [{"type": "text", "text": json.dumps(
        {"toolsets": {"TS.One": {"name": "TS.One", "tools": [{"name": "execute_python"}]}}})}]}}
    client.rpc = fake_rpc_factory({"list_toolsets": list_env, "describe_toolsets": desc_env})
    out = client.describe_toolsets()
    check("describe_toolsets parses list_toolsets text",
          out.get("count") == 2 and "EditorToolset.EditorAppToolset" in out.get("toolsets", []),
          json.dumps(out))
    out = client.describe_tools("TS.One")
    check("describe_tools unwraps per-toolset entry",
          out.get("name") == "TS.One" and out.get("tools", [{}])[0].get("name") == "execute_python",
          json.dumps(out))


def test_grounded_snippet_enum_name():
    # G4 live-verified (UE 5.9): the Python bindings expose the trace-debug
    # enum as unreal.DrawDebugTrace; unreal.EDrawDebugTrace does not exist
    # and the snippet died on it live. Guard the spelling.
    from treebridge_helpers.verify import _GROUNDED_SNIPPET
    check("grounded snippet uses DrawDebugTrace", "unreal.DrawDebugTrace.NONE" in _GROUNDED_SNIPPET)
    check("grounded snippet has no EDrawDebugTrace", "EDrawDebugTrace" not in _GROUNDED_SNIPPET)


def main() -> int:
    test_run_py_shape()
    test_run_py_return_value_shape()
    test_grounded_snippet_enum_name()
    test_describe_shapes()
    test_capture_shape()
    test_transport()
    test_server_verbs()
    print("\nFAILURES:", FAILS if FAILS else "none")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
