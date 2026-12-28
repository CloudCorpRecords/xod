import os
import sys, json
sys.path.insert(0, os.path.join(os.path.expanduser("~"), r"tree-ue"))
sys.argv = sys.argv[:1]
import mcp
mcp.init()
import p9_lib as P

code = r'''
import unreal, json, traceback
out = {}
EAL = unreal.EditorAssetLibrary
EAS = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
LES = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
try:
    tcls = unreal.load_class(None, '/Game/Testing/BP_TickCounter.BP_TickCounter_C')
    spots = {
        '/Game/Modes/Platformer/Lvl_PlatA': (0, 0, 300),
        '/Game/Modes/Survival/Lvl_TopDown': (0, 0, 300),
        '/Game/Modes/Collect/Lvl_Collect': (0, 0, 300),
        '/Game/World/Arena/Lvl_Arena': (0, 0, 300),
        '/Game/World/Lvl_World_WP': (1000, -9500, 1400),
    }
    for path, (x, y, z) in spots.items():
        LES.load_level(path)
        have = [a for a in EAS.get_all_level_actors() if a.get_class().get_name() == 'BP_TickCounter_C']
        if not have:
            EAS.spawn_actor_from_class(tcls, unreal.Vector(x, y, z))
        if 'Lvl_World_WP' in path:
            ok = unreal.EditorLoadingAndSavingUtils.save_dirty_packages(True, True)
            out['main_save_dirty'] = ok
        else:
            out[path.split('/')[-1]] = EAL.save_asset(path)
        actors = EAS.get_all_level_actors()
        out[path.split('/')[-1] + '_tickers'] = len([a for a in actors if a.get_class().get_name() == 'BP_TickCounter_C'])
    # verify WP persistence with a reload
    LES.load_level('/Game/Modes/Collect/Lvl_Collect')
    LES.load_level('/Game/World/Lvl_World_WP')
    actors = EAS.get_all_level_actors()
    out['main_tickers_after_reload'] = len([a for a in actors if a.get_class().get_name() == 'BP_TickCounter_C'])
except Exception:
    out['traceback'] = traceback.format_exc()[-800:]
json.dumps(out, default=str)
'''
print(json.dumps(P.run_py(code), indent=1)[:1800])
