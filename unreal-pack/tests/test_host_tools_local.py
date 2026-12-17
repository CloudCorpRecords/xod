#!/usr/bin/env python3
"""Contract tests for the Pass 27 host recovery tools (pack 0.2.0) plus the
Pass 34 desktop_text_entry tool. No editor and no Windows host needed —
this suite pins the NON-Windows contract:

1. All seven host tools (desktop_window_inventory, dialog_dismiss,
   desktop_screenshot, editor_state, editor_recover, crash_diagnose,
   desktop_text_entry) return {ok: false, error: "windows_host_required"}
   when the server runs on a non-Windows host, and never shell out to
   PowerShell there.
2. The server registers all seven in TOOLS and _IMPLEMENTED (so tools/list
   shows them as IMPLEMENTED, not stubs).
3. editor_recover/editor_state honor the no-watchdog rule statically: the
   module source contains no scheduling/daemon constructs (no schtasks
   creation, no threading.Timer, no while-True loop).

The live Windows proof (server running on the editor host) is a separate
manual step: call editor_state + desktop_window_inventory against the real
desktop and read the results back.

Run with the pack venv:  .venv/bin/python tests/test_host_tools_local.py
"""
import os
import sys

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "helpers"))
sys.path.insert(0, os.path.join(ROOT, "mcp-server", "src"))

from xod_unreal_mcp import host_tools

FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


if host_tools.IS_WINDOWS:
    print("SKIP — this suite pins the non-Windows contract; run it on the build VM.")
    sys.exit(0)

HOST_TOOLS = ["desktop_window_inventory", "dialog_dismiss", "desktop_screenshot",
              "editor_state", "editor_recover", "crash_diagnose", "desktop_text_entry"]

# 1. non-Windows contract
for fn_name, fn, args in [
    ("desktop_window_inventory", host_tools.desktop_window_inventory, {}),
    ("dialog_dismiss", host_tools.dialog_dismiss, {}),
    ("desktop_screenshot", host_tools.desktop_screenshot, {}),
    ("editor_state", host_tools.editor_state, {}),
    ("editor_recover", host_tools.editor_recover, {}),
    ("crash_diagnose", host_tools.crash_diagnose, {}),
    ("desktop_text_entry", host_tools.desktop_text_entry, {"text": "Ka-52"}),
]:
    r = fn(**args)
    check(f"{fn_name} returns windows_host_required off-Windows",
          r.get("ok") is False and r.get("error") == "windows_host_required", str(r)[:200])

# 2. server registration
from xod_unreal_mcp import server
tool_names = [t.name for t in server.TOOLS]
for n in HOST_TOOLS:
    check(f"server TOOLS contains {n}", n in tool_names)
    check(f"server _IMPLEMENTED contains {n}", n in server._IMPLEMENTED)
    check(f"{n} is not a stub", n not in server._STUB_MAP)
desc = {t.name: t.description for t in server.TOOLS}
for n in HOST_TOOLS:
    check(f"{n} description marks IMPLEMENTED", desc[n].startswith("[IMPLEMENTED"))

# 3. no-watchdog static contract
src = open(os.path.join(ROOT, "mcp-server", "src", "xod_unreal_mcp", "host_tools.py")).read()
for banned in ["schtasks /create", "threading.Timer", "while True", "set_interval", "schedule.every"]:
    check(f"host_tools has no watchdog construct {banned!r}", banned not in src)

# 4. editor_state ping regression (Pass 28 — Tree main's live proof of 0.2.0
# found the ping broken against a HEALTHY editor: port 8000 default, a call
# to UEClient.initialize() which does not exist, and a run_python() the
# client does not have). Pin the failure modes statically...
for banned in [".initialize()", "run_python(", "127.0.0.1:8000", "UE_MCP_TIMEOUT"]:
    check(f"host_tools ping has no 0.2.0 defect {banned!r}", banned not in src)
import inspect
default_url = inspect.signature(host_tools.editor_state).parameters["mcp_url"].default
check("editor_state defaults to the editor MCP endpoint (8123)",
      default_url == "http://127.0.0.1:8123/mcp", str(default_url))

# ...and behaviorally: a fake client shaped EXACTLY like the real one (init(),
# no initialize(), no run_python()) must ping clean, with the caller's
# timeout reaching the client constructor.
import types

calls = {}


class FakeUEClient:
    def __init__(self, url="http://127.0.0.1:8123/mcp", timeout=120.0):
        calls["url"] = url
        calls["timeout"] = timeout

    def init(self):
        calls["init"] = True
        return {}


class FakeEditor:
    def __init__(self, client):
        calls["editor_client_ok"] = isinstance(client, FakeUEClient)

    def run_py(self, code):
        calls["run_py_code"] = code
        return {"level": "/Game/World/CityBattle/Lvl_CityBattle.Lvl_CityBattle", "err": None}


_saved = {k: sys.modules.get(k) for k in
          ("treebridge_helpers", "treebridge_helpers.client", "treebridge_helpers.editor")}
_pkg = types.ModuleType("treebridge_helpers")
_mod_client = types.ModuleType("treebridge_helpers.client")
_mod_client.UEClient = FakeUEClient
_mod_client.UEClientError = type("UEClientError", (RuntimeError,), {})
_mod_editor = types.ModuleType("treebridge_helpers.editor")
_mod_editor.Editor = FakeEditor
sys.modules["treebridge_helpers"] = _pkg
sys.modules["treebridge_helpers.client"] = _mod_client
sys.modules["treebridge_helpers.editor"] = _mod_editor
try:
    ok, level, err = host_tools._ping_editor("http://127.0.0.1:8123/mcp", 3.5)
    check("_ping_editor succeeds against the real client shape", ok is True and err is None,
          f"ok={ok} err={err}")
    check("_ping_editor returns the level read via run_py",
          level == "/Game/World/CityBattle/Lvl_CityBattle.Lvl_CityBattle", str(level))
    check("_ping_editor called init() (not initialize())", calls.get("init") is True)
    check("_ping_editor passed the timeout to the client", calls.get("timeout") == 3.5,
          str(calls.get("timeout")))
    check("_ping_editor snippet ends in a json.dumps expression",
          "json.dumps(" in (calls.get("run_py_code") or ""))

    class DeadUEClient(FakeUEClient):
        def init(self):
            raise RuntimeError("editor MCP unreachable (fake)")

    _mod_client.UEClient = DeadUEClient
    ok2, level2, err2 = host_tools._ping_editor("http://127.0.0.1:8123/mcp", 1.0)
    check("_ping_editor reports an unreachable editor without raising",
          ok2 is False and level2 is None and "unreachable" in (err2 or ""), str(err2))

    class UnparsedEditor(FakeEditor):
        def run_py(self, code):
            return {"raw_text": "traceback (fake)"}

    _mod_client.UEClient = FakeUEClient
    _mod_editor.Editor = UnparsedEditor
    ok3, level3, err3 = host_tools._ping_editor("http://127.0.0.1:8123/mcp", 1.0)
    check("_ping_editor stays responsive but surfaces an unparsed level read",
          ok3 is True and level3 is None and "level_read_unparsed" in (err3 or ""), str(err3))
finally:
    for k, v in _saved.items():
        if v is None:
            sys.modules.pop(k, None)
        else:
            sys.modules[k] = v

# 5. desktop_text_entry static contract (Pass 34): the three proven routes
# are present in the source, the method default is 'auto', and the tool
# never claims success without a read-back (the PS ends in a verified flag
# driven by Test-Landed).
sig = inspect.signature(host_tools.desktop_text_entry)
check("desktop_text_entry method defaults to 'auto'",
      sig.parameters["method"].default == "auto", str(sig.parameters["method"].default))
for needle in ["SendTextUnicode", "ValuePattern", "Set-Clipboard", "Test-Landed"]:
    check(f"host_tools text-entry source carries {needle!r}", needle in src)

print()
if FAILS:
    print(f"{len(FAILS)} FAILURES: {FAILS}")
    sys.exit(1)
print("ALL HOST-TOOL CONTRACT TESTS PASSED")
