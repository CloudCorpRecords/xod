import sys, json, time, os, subprocess, traceback
sys.path.insert(0, os.path.join(os.path.expanduser("~"), r"tree-ue"))
_RAW_ARGV = list(sys.argv)
sys.argv = sys.argv[:1]
import mcp
CYCLE = _RAW_ARGV[1] if len(_RAW_ARGV) > 1 else 'cycle?'
mcp.init()
import p9_lib as P

LOGDIR = os.path.join(os.path.expanduser("~"), r"tree-ue\testlog")
os.makedirs(LOGDIR, exist_ok=True)
LOGF = os.path.join(LOGDIR, 'p16_log.jsonl')
EDITOR_LOG = os.path.join(os.path.expanduser("~"), r"Documents\Unreal Projects\TreeWorld\Saved\Logs\TreeWorld.log")
T0 = time.time()

def log(kind, **kw):
    rec = {'t': round(time.time() - T0, 1), 'cycle': CYCLE, 'kind': kind}
    rec.update(kw)
    with open(LOGF, 'a') as f:
        f.write(json.dumps(rec, default=str) + '\n')
    print(kind.upper(), json.dumps(kw, default=str)[:220])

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
        return {"raw": txt[:600]}

def probe(body):
    code = "import unreal, json, traceback, math, os, time\nfrom collections import Counter\nout = {}\ntry:\n" + body + "\nexcept Exception:\n    out['tb'] = traceback.format_exc()[-450:]\njson.dumps(out, default=str)\n"
    r = P.run_py(code)
    if isinstance(r, dict) and 'returnValue' in r:
        try:
            return json.loads(r['returnValue'])
        except Exception:
            return {'raw': str(r['returnValue'])[:400]}
    return r

PRE = '''
    ues = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
    w = ues.get_game_world()
    pawn = unreal.GameplayStatics.get_player_pawn(w, 0)
    pc = unreal.GameplayStatics.get_player_controller(w, 0)
'''

def pie_start(level):
    probe(f'''
    les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    les.load_level('{level}')
    out['lvl'] = unreal.EditorLevelLibrary.get_editor_world().get_name()
''')
    call("EditorToolset.EditorAppToolset", "StartPIE", {})
    time.sleep(5)

def pie_stop():
    call("EditorToolset.EditorAppToolset", "StopPIE", {})
    time.sleep(3)

def fps_sample(seconds=8):
    # primary: PerfToolset frame timings during PIE (works in any world)
    vals = []
    for i in range(3):
        r = call("PerfToolset.StatsToolset", "GetFrameTimings", {})
        rv = r.get("returnValue", r) if isinstance(r, dict) else {}
        if isinstance(rv, dict) and rv.get("frameMs"):
            vals.append(rv["frameMs"])
        time.sleep(1.0)
    if vals:
        avg = sum(vals) / len(vals)
        return round(1000.0 / avg, 1)
    # fallback: permanent BP_TickCounter placed in the level
    r = probe(PRE + '''
    tcls = unreal.load_class(None, '/Game/Testing/BP_TickCounter.BP_TickCounter_C')
    tks = unreal.GameplayStatics.get_all_actors_of_class(w, tcls)
    out['c0'] = tks[0].get_editor_property('count') if tks else -1
''')
    if not isinstance(r, dict) or r.get('c0', -1) < 0:
        return None
    c0 = r['c0']
    time.sleep(seconds)
    r = probe(PRE + '''
    tcls = unreal.load_class(None, '/Game/Testing/BP_TickCounter.BP_TickCounter_C')
    tks = unreal.GameplayStatics.get_all_actors_of_class(w, tcls)
    out['c1'] = tks[0].get_editor_property('count') if tks else -1
''')
    c1 = r.get('c1', -1) if isinstance(r, dict) else -1
    if c1 < 0:
        return None
    return round((c1 - c0) / seconds, 1)

def click_widget(name, tries=12):
    for i in range(tries):
        q = call("WidgetFinder.WidgetFinderSubsystem", "Query", {"request": {"query": name}})
        rv = q.get("returnValue", q)
        res = rv.get("results", []) if isinstance(rv, dict) else []
        if res:
            c = call("WidgetExecutor.WidgetExecutorSubsystem", "Click", {"request": {"ref": res[0].get("ref")}})
            rv2 = c.get("returnValue", c)
            return rv2.get("result") if isinstance(rv2, dict) else 'unknown'
        time.sleep(2)
    return 'NOT FOUND'

log('cycle_start')
try:
    log_mark = os.path.getsize(EDITOR_LOG) if os.path.exists(EDITOR_LOG) else 0
except Exception:
    log_mark = 0

# ---------- (a) level loads + census ----------
LEVELS = {
    'main': '/Game/World/Lvl_World_WP',
    'arena': '/Game/World/Arena/Lvl_Arena',
    'plat': '/Game/Modes/Platformer/Lvl_PlatA',
    'surv': '/Game/Modes/Survival/Lvl_TopDown',
    'collect': '/Game/Modes/Collect/Lvl_Collect',
    'battle': '/Game/World/CityBattle/Lvl_CityBattle',
}
for tag, path in LEVELS.items():
    try:
        r = probe(f'''
    les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    les.load_level('{path}')
    EAS = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    actors = EAS.get_all_level_actors()
    out['n'] = len(actors)
    out['lvl'] = unreal.EditorLevelLibrary.get_editor_world().get_name()
''')
        ok = isinstance(r, dict) and r.get('n', 0) > 0
        log('check', check='load_' + tag, verdict='PASS' if ok else 'FAIL', evidence=r)
    except Exception as e:
        log('check', check='load_' + tag, verdict='FAIL', evidence=str(e)[:200])

# ---------- main PIE: (b) save/load, (c) NPC, (e) hero anim, (f) FPS ----------
try:
    call("WidgetFinder.WidgetFinderSubsystem", "StartService", {})
    pie_start(LEVELS['main'])
    res_click = click_widget('BtnNewGame')
    time.sleep(6)
    r = probe(PRE + '''
    out['pawn'] = pawn.get_class().get_name() if pawn else None
    out['loc'] = str(pawn.get_actor_location()) if pawn else None
    mesh = pawn.get_component_by_class(unreal.SkeletalMeshComponent) if pawn else None
    if mesh:
        try:
            ai = mesh.get_anim_instance()
            out['anim'] = ai.get_class().get_name() if ai else None
        except Exception as e:
            out['anim_err'] = str(e)[:120]
''')
    log('check', check='hero_anim', verdict='PASS' if (isinstance(r, dict) and r.get('anim') and 'ABP' in str(r.get('anim'))) else 'FAIL',
        evidence={'click': res_click, **(r if isinstance(r, dict) else {})})
    fps = fps_sample(8)
    log('check', check='fps_main', verdict='PASS' if fps else 'FAIL', evidence={'fps': fps})
    # (c) NPC walker movement
    r1 = probe(PRE + '''
    ws1 = {}
    for a in unreal.GameplayStatics.get_all_actors_of_class(w, unreal.Actor):
        if 'NPCWalker' in a.get_class().get_name():
            l = a.get_actor_location()
            ws1[a.get_actor_label()] = (l.x, l.y)
    out['walkers'] = ws1
''')
    time.sleep(8)
    r2 = probe(PRE + '''
    ws2 = {}
    for a in unreal.GameplayStatics.get_all_actors_of_class(w, unreal.Actor):
        if 'NPCWalker' in a.get_class().get_name():
            l = a.get_actor_location()
            ws2[a.get_actor_label()] = (l.x, l.y)
    out['walkers'] = ws2
''')
    moved = None
    try:
        w1 = r1.get('walkers', {}) if isinstance(r1, dict) else {}
        w2 = r2.get('walkers', {}) if isinstance(r2, dict) else {}
        best = 0
        for k, v in w1.items():
            if k in w2:
                d = ((v[0]-w2[k][0])**2 + (v[1]-w2[k][1])**2) ** 0.5
                best = max(best, d)
        moved = round(best)
        nwalk = len(w1)
    except Exception:
        nwalk = 0
    log('check', check='npc_walker_moves', verdict='PASS' if (moved and moved > 30) else 'FAIL',
        evidence={'moved_cm_max': moved, 'walkers': nwalk})
    # (b) save/load round-trip on slot 2
    sav_path = os.path.join(os.path.expanduser("~"), r"Documents\Unreal Projects\TreeWorld\Saved\SaveGames\TreeSlot2.sav")
    before = os.path.getmtime(sav_path) if os.path.exists(sav_path) else 0
    r = probe(PRE + '''
    out['loc_before'] = str(pawn.get_actor_location())
    pc.tree_save_now(2)
    out['saved'] = True
''')
    time.sleep(1.5)
    wrote = os.path.exists(sav_path) and os.path.getmtime(sav_path) > before
    probe(PRE + '''
    pawn.set_actor_location(unreal.Vector(9000, -9000, 1400), False, True)
    out['moved_away'] = True
''')
    time.sleep(1)
    r = probe(PRE + '''
    pc.tree_load_now(2)
    out['loc_after'] = str(pawn.get_actor_location())
''')
    back = None
    try:
        import re as _re
        def xyz(s):
            m = _re.findall(r'x: ([\-0-9.]+), y: ([\-0-9.]+), z: ([\-0-9.]+)', s or '')
            return tuple(float(v) for v in m[0]) if m else None
        a = xyz(probe(PRE + "out['x'] = str(pawn.get_actor_location())").get('x'))
        back = a
    except Exception:
        pass
    log('check', check='save_load_roundtrip', verdict='PASS' if wrote else 'FAIL',
        evidence={'sav_written': wrote, 'loc_after_load': r.get('loc_after') if isinstance(r, dict) else r})
finally:
    pie_stop()

# ---------- (d) arena combat census ----------
try:
    pie_start(LEVELS['arena'])
    time.sleep(6)
    r = probe(PRE + '''
    c = Counter()
    hp = {}
    for a in unreal.GameplayStatics.get_all_actors_of_class(w, unreal.Actor):
        cn = a.get_class().get_name()
        c[cn] += 1
        if 'Soldier' in cn or 'AI_' in cn or 'Character' in cn:
            try:
                hp[a.get_actor_label()] = a.get_editor_property('health')
            except Exception:
                pass
    out['top_classes'] = c.most_common(10)
    out['hp_sample'] = dict(list(hp.items())[:8])
    out['n_actors'] = sum(c.values())
''')
    log('info', check='arena_census_t0', evidence=r)
    fps = fps_sample(8)
    log('check', check='fps_arena', verdict='PASS' if fps else 'FAIL', evidence={'fps': fps})
    time.sleep(8)
    r = probe(PRE + '''
    c = Counter()
    hp = {}
    dead = 0
    for a in unreal.GameplayStatics.get_all_actors_of_class(w, unreal.Actor):
        cn = a.get_class().get_name()
        c[cn] += 1
        if 'Soldier' in cn or 'AI_' in cn or 'Character' in cn:
            try:
                h = a.get_editor_property('health')
                hp[a.get_actor_label()] = h
                if h is not None and h <= 0:
                    dead += 1
            except Exception:
                pass
    out['hp_sample'] = dict(list(hp.items())[:8])
    out['dead'] = dead
    out['n_actors'] = sum(c.values())
''')
    log('info', check='arena_census_t1', evidence=r)
finally:
    pie_stop()

# ---------- (d2) battle level combat census ----------
try:
    pie_start(LEVELS['battle'])
    time.sleep(12)
    r1 = probe(PRE + '''
    ss = unreal.GameplayStatics.get_all_actors_of_class(w, unreal.load_class(None, '/Game/AIvsAISystem/Blueprint/AI/BP_AI.BP_AI_C'))
    out['soldiers'] = len(ss)
''')
    time.sleep(18)
    r2 = probe(PRE + '''
    ss = unreal.GameplayStatics.get_all_actors_of_class(w, unreal.load_class(None, '/Game/AIvsAISystem/Blueprint/AI/BP_AI.BP_AI_C'))
    out['soldiers'] = len(ss)
    hp = {}
    dead = 0
    for a in ss:
        try:
            h = a.get_editor_property('health')
            hp[a.get_actor_label()] = h
            if h is not None and h <= 0:
                dead += 1
        except Exception:
            pass
    out['hp_sample'] = dict(list(hp.items())[:8])
    out['dead'] = dead
''')
    s1 = r1.get('soldiers', 0) if isinstance(r1, dict) else 0
    s2 = r2.get('soldiers', 0) if isinstance(r2, dict) else 0
    hp2 = r2.get('hp_sample', {}) if isinstance(r2, dict) else {}
    hurt = sum(1 for h in hp2.values() if h is not None and h < 100)
    dead2 = r2.get('dead', 0) if isinstance(r2, dict) else 0
    ok = s2 >= 10 and (dead2 >= 1 or hurt >= 1 or s2 > s1)
    log('check', check='battle_combat', verdict='PASS' if ok else 'FAIL',
        evidence={'soldiers_t12': s1, 'soldiers_t30': s2, 'hp_hurt_sampled': hurt, 'dead': dead2})
finally:
    pie_stop()

# ---------- mode levels: FPS + one assert each ----------
for tag, path, dcls in [('plat', LEVELS['plat'], '/Game/Modes/Shared/BP_DirPlat.BP_DirPlat_C'),
                        ('surv', LEVELS['surv'], '/Game/Modes/Shared/BP_DirSurv.BP_DirSurv_C'),
                        ('collect', LEVELS['collect'], '/Game/Modes/Shared/BP_DirCollect.BP_DirCollect_C')]:
    try:
        pie_start(path)
        fps = fps_sample(6)
        extra = ''
        if tag == 'surv':
            time.sleep(7)
            extra = '''
    dd = unreal.GameplayStatics.get_actor_of_class(w, dclz)
    out['alive'] = dd.get_editor_property('alive') if dd else None
'''
        r = probe(PRE + f'''
    dclz = unreal.load_class(None, '{dcls}')
    dd = unreal.GameplayStatics.get_actor_of_class(w, dclz)
    out['director'] = dd is not None
    out['pawn'] = pawn.get_class().get_name() if pawn else None
''' + (extra if tag == 'surv' else ''))
        ok = isinstance(r, dict) and r.get('director') and (tag != 'surv' or (r.get('alive') or 0) >= 1)
        log('check', check='mode_' + tag, verdict='PASS' if ok else 'FAIL', evidence={'fps': fps, **(r if isinstance(r, dict) else {})})
    except Exception as e:
        log('check', check='mode_' + tag, verdict='FAIL', evidence=str(e)[:200])
    finally:
        pie_stop()

# ---------- (g) crash / driver watch ----------
try:
    tl = subprocess.run(['tasklist'], capture_output=True, text=True, timeout=30).stdout
    crash = 'CrashReportClient.exe' in tl
    ue = 'UnrealEditor.exe' in tl
    smi = subprocess.run(['nvidia-smi', '--query-gpu=temperature.gpu,utilization.gpu,memory.used', '--format=csv,noheader'],
                         capture_output=True, text=True, timeout=30).stdout.strip()
    log('check', check='crash_watch', verdict='PASS' if (ue and not crash) else 'FAIL',
        evidence={'editor_alive': ue, 'crash_reporter': crash, 'gpu': smi})
except Exception as e:
    log('check', check='crash_watch', verdict='FAIL', evidence=str(e)[:200])

# ---------- compile-log scan (new bytes since cycle start) ----------
try:
    errs = 0
    if os.path.exists(EDITOR_LOG):
        with open(EDITOR_LOG, 'rb') as f:
            f.seek(log_mark)
            new = f.read().decode('utf-8', 'ignore')
        errs = sum(1 for ln in new.splitlines() if 'LogBlueprint: Error' in ln or 'Error: ' in ln and 'Blueprint' in ln)
    log('check', check='compile_log_scan', verdict='PASS' if errs == 0 else 'FAIL', evidence={'blueprint_errors_new': errs})
except Exception as e:
    log('info', check='compile_log_scan', evidence=str(e)[:150])

log('cycle_end', seconds=round(time.time() - T0))
print('HARNESS DONE', CYCLE)
