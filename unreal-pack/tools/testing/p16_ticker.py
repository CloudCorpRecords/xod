import os
import sys, json, time
sys.path.insert(0, os.path.join(os.path.expanduser("~"), r"tree-ue"))
sys.argv = sys.argv[:1]
import mcp
mcp.init()
import p9_lib as P

code = r'''
import unreal, json, traceback
out = {}
EAL = unreal.EditorAssetLibrary
AT = unreal.AssetToolsHelpers.get_asset_tools()
TB = unreal.TreeBridgeLibrary
BEL = unreal.BlueprintEditorLibrary
try:
    path = '/Game/Testing/BP_TickCounter'
    if not EAL.does_asset_exist(path):
        fac = unreal.BlueprintFactory()
        fac.set_editor_property('parent_class', unreal.Actor)
        bp = AT.create_asset('BP_TickCounter', '/Game/Testing', unreal.Blueprint, fac)
        out['var'] = repr(TB.add_variable_to_blueprint(bp, 'Count', 'int'))[:50]
        BEL.compile_blueprint(bp)
        out['created'] = EAL.save_asset(path)
    else:
        out['existed'] = True
except Exception:
    out['traceback'] = traceback.format_exc()[-600:]
json.dumps(out, default=str)
'''
print("CREATE:", json.dumps(P.run_py(code))[:600])

def call(toolset, tool, args=None):
    r = mcp.rpc("tools/call", {"name": "call_tool", "arguments": {"toolset_name": toolset, "tool_name": tool, "arguments": args or {}}})
    res = (r.get("result") or {}) if isinstance(r, dict) else {}
    txt = ""
    for c in res.get("content", []):
        if c.get("type") == "text":
            txt += c["text"]
    try:
        return json.loads(txt)
    except Exception:
        return {"raw": txt[:1200]}

def W(path, scope, dsl):
    for attempt in range(5):
        r = call("BlueprintToolsets.BlueprintDslToolset", "Write", {"assetPath": path, "dsl": dsl, "scope": scope})
        s = json.dumps(r)
        if "slow task" not in s:
            ok = "returnValue" in r
            print(("OK  " if ok else "FAIL"), scope, "" if ok else s[:350])
            return r
        time.sleep(6)
    print("SLOWFAIL", scope)

W("/Game/Testing/BP_TickCounter", "EventGraph", '''(event `self.ReceiveTick`
  (params (DeltaSeconds :type "Float (single-precision)"))
  (set `self.Count` (+ (self.Count) 1)))''')

code2 = r'''
import unreal, json
out = {}
bp = unreal.EditorAssetLibrary.load_asset('/Game/Testing/BP_TickCounter')
unreal.BlueprintEditorLibrary.compile_blueprint(bp)
out['saved'] = unreal.EditorAssetLibrary.save_asset('/Game/Testing/BP_TickCounter')
json.dumps(out)
'''
print("SAVE:", json.dumps(P.run_py(code2))[:250])
