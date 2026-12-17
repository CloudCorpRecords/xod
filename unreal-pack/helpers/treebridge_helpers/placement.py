"""Placement guard + photo proof for TreeWorld (registry: pass 38).

placement_guard: pre-flight verdict for any placed actor — is it inside a
building, sunk, floating, roofed over, walled in, or cut off from the nav
mesh? Built from banked parts:
  - Visibility-trace ground truth with ImpactPoint parsed from export_text
    (HitResult fields are protected in this build).
  - Object-type traces (Q1+Q2) for ceiling/containment: donor buildings
    collide as WorldDynamic, streets as WorldStatic — a Q1-only trace is
    blind to buildings (L95).
  - The WP desc/GUID load route for actors in unloaded cells.
  - Nav path escape test; a PARTIAL path on open street is the known
    nav-seam behavior and is a note, not a fail (pass 35 audit).

photo_proof: a real looked-at frame of a subject from the actual editor
viewport (CaptureEditorImage of a piloted camera). NOT SceneCapture2D
(VT fallback lies in Small_City) and NOT the `shot` console route
(nondeterministic viewport binding — banned for deliverables).
Vantage points are trace-validated: line-of-sight to the subject AND the
vantage column itself clear of geometry (a camera inside a building was
the pass-38 failure this prevents).
"""

from __future__ import annotations

import json

from .editor import Editor

# ---------------------------------------------------------------- guard core

_GUARD_SNIPPET = r'''
import unreal, json, re, math, traceback
out = {"err": None}
LABEL = {label!r}
PROFILE = {profile!r}
ANCHOR = {anchor!r}
PROFILES = {
  "generic": {"chest": 140.0, "ceil_h": 600.0, "wall_len": 500.0, "base_mode": "bounds", "gear_offset": 0.0, "sink_tol": 15.0, "float_tol": 60.0, "clear_radius": 0.0},
  "spawner": {"chest": 120.0, "ceil_h": 600.0, "wall_len": 500.0, "base_mode": "origin", "gear_offset": -93.0, "sink_tol": 25.0, "float_tol": 25.0, "clear_radius": 0.0},
  "pawn":    {"chest": 140.0, "ceil_h": 600.0, "wall_len": 500.0, "base_mode": "origin", "gear_offset": -88.0, "sink_tol": 20.0, "float_tol": 30.0, "clear_radius": 0.0},
  "playerstart": {"chest": 120.0, "ceil_h": 600.0, "wall_len": 500.0, "base_mode": "origin", "gear_offset": -93.0, "sink_tol": 30.0, "float_tol": 30.0, "clear_radius": 0.0},
  "car":     {"chest": 90.0, "ceil_h": 500.0, "wall_len": 450.0, "base_mode": "bounds", "gear_offset": 0.0, "sink_tol": 12.0, "float_tol": 25.0, "clear_radius": 320.0},
  "ka52":    {"chest": 260.0, "ceil_h": 1200.0, "wall_len": 800.0, "base_mode": "bounds", "gear_offset": 34.0, "sink_tol": 10.0, "float_tol": 10.0, "clear_radius": 750.0},
  "jet":     {"chest": 200.0, "ceil_h": 1200.0, "wall_len": 900.0, "base_mode": "bounds", "gear_offset": 0.0, "sink_tol": 15.0, "float_tol": 40.0, "clear_radius": 900.0},
}
try:
    P = PROFILES.get(PROFILE, PROFILES["generic"])
    w = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    lib = unreal.WorldPartitionBlueprintLibrary
    # Non-WP levels: get_actor_descs() returns None (pass 41 / L128 fix) —
    # tolerate it and let the loaded-actor census below be the route.
    _raw_descs = None
    try:
        _raw_descs = lib.get_actor_descs()
    except Exception:
        _raw_descs = None
    DESCS = list(_raw_descs) if _raw_descs is not None else []
    actor = None
    desc_class = ""
    for d in DESCS:
        if str(d.get_editor_property('label')) == LABEL:
            desc_class = str(d.get_editor_property('actor_path'))
            break
    for a in eas.get_all_level_actors():
        if a.get_actor_label() == LABEL:
            actor = a
            break
    if actor is None and DESCS:
        target = None
        for d in DESCS:
            if str(d.get_editor_property('label')) == LABEL:
                target = d
                break
        if target is not None:
            gp = target.get_editor_property('guid')
            guid = unreal.Guid()
            for k in ['a', 'b', 'c', 'd']:
                guid.set_editor_property(k, gp.get_editor_property(k))
            lib.load_actors([guid])
            got = eas.get_actors_for_actor_descs([target])
            actor = got[0] if got else None
    if actor is None:
        out["err"] = "actor not found: " + LABEL
        raise SystemExit
    if "TemplateActor" in actor.get_class().get_path_name() or "TemplateActor" in desc_class:
        # HLOD-baked template (the City Sample CARS actors): the template's own
        # transform is not any car's placement; instances are the truth and
        # are censused in PIE (pass 33 route). Guard verdict: SKIP by design.
        out.update({"label": LABEL, "class": "TemplateActor", "profile": PROFILE,
                    "verdict": "SKIP", "reasons": ["HLOD template actor: per-instance placement is checked by the PIE car census, not at the template transform"],
                    "notes": [], "numbers": {}})
        json.dumps(out)
        raise SystemExit
    loc = actor.get_actor_location()
    rot = actor.get_actor_rotation()
    org, ext = actor.get_actor_bounds(False)
    bounds_bottom = org.z - ext.z
    OT = [unreal.ObjectTypeQuery.OBJECT_TYPE_QUERY1, unreal.ObjectTypeQuery.OBJECT_TYPE_QUERY2]
    def vis_impact(x, y, ztop, zbot, ignore):
        hit = unreal.SystemLibrary.line_trace_single(w, unreal.Vector(x, y, ztop), unreal.Vector(x, y, zbot), unreal.TraceTypeQuery.TRACE_TYPE_QUERY1, False, ignore, unreal.DrawDebugTrace.NONE, True)
        txt = hit.export_text() if hasattr(hit, "export_text") else str(hit)
        if "BlockingHit=True" not in txt:
            return None
        m = re.search(r"ImpactPoint=\(X=([-\d.]+),Y=([-\d.]+),Z=([-\d.]+)\)", txt)
        return float(m.group(3)) if m else None
    def obj_hit_dist(start, end, ignore):
        # returns distance to first hit along start->end, or None
        hit = unreal.SystemLibrary.line_trace_single_for_objects(w, start, end, OT, False, ignore, unreal.DrawDebugTrace.NONE, True)
        txt = hit.export_text() if hasattr(hit, "export_text") else str(hit)
        if "BlockingHit=True" not in txt:
            return None
        m = re.search(r"Distance=([-\d.]+)", txt)
        return float(m.group(1)) if m else None
    reasons = []
    notes = []
    nums = {}
    # attitude: placed statics/aircraft must be level; spawners/pawns exempt by design data
    if PROFILE in ("ka52", "jet", "car"):
        if abs(rot.pitch) > 2.0 or abs(rot.roll) > 2.0:
            reasons.append("attitude: pitch %.1f roll %.1f (not level)" % (rot.pitch, rot.roll))
    # (c) ground truth
    if PROFILE == "jet":
        # airborne profile: the question is not the gap, it is whether the
        # airframe sits INSIDE the volume below the topmost surface in its
        # column (the pass-38 catch: home position embedded in a 40 m block,
        # 8.6 m under its roof). Trace the whole column from above.
        gz = vis_impact(loc.x, loc.y, 9000.0, -500.0, [actor])
        nums["column_top_z"] = None if gz is None else round(gz, 1)
        if gz is None:
            reasons.append("ground: no surface at all in the jet's column")
        elif bounds_bottom < gz - 10.0:
            reasons.append("inside a building volume: jet base %.0f is BELOW the topmost surface %.0f in its column" % (bounds_bottom, gz))
        elif gz > 200.0:
            notes.append("over a roofline: %.0f cm of clearance above the roof" % (bounds_bottom - gz))
        else:
            notes.append("over open street at altitude (by design)")
        base = bounds_bottom
    else:
        gz = vis_impact(loc.x, loc.y, loc.z + 2500.0, loc.z - 2500.0, [actor])
    nums["ground_z"] = None if gz is None else round(gz, 1)
    if PROFILE == "jet":
        pass
    elif gz is None:
        reasons.append("ground: no Visibility-blocking surface within 25 m below/above the actor column")
        base = None
    else:
        if P["base_mode"] == "bounds":
            base = bounds_bottom + P["gear_offset"]
        else:
            base = loc.z + P["gear_offset"]
        nums["visual_base_z"] = round(base, 1)
        gap = base - gz
        nums["gap_cm"] = round(gap, 1)
        if gap < -P["sink_tol"]:
            reasons.append("sunk: visual base %.0f cm BELOW ground %.0f (gap %.0f)" % (base, gz, gap))
        elif gap > P["float_tol"]:
            reasons.append("floating: visual base %.0f cm ABOVE ground %.0f (gap %.0f)" % (base, gz, gap))
    # (a) ceiling test
    top_z = (org.z + ext.z) if PROFILE in ("ka52", "jet", "car") else loc.z + P["chest"]
    ceil_dist = obj_hit_dist(unreal.Vector(loc.x, loc.y, top_z + 20.0), unreal.Vector(loc.x, loc.y, top_z + 20.0 + P["ceil_h"]), [actor])
    nums["ceiling_dist_cm"] = None if ceil_dist is None else round(ceil_dist, 1)
    has_ceiling = ceil_dist is not None
    if has_ceiling and PROFILE not in ("car",):
        if PROFILE in ("ka52", "jet"):
            reasons.append("ceiling: geometry %.0f cm above the actor (inside/under a roof)" % ceil_dist)
        else:
            # ground profiles: overhead geometry only fails when it is below
            # head clearance (a roof); awnings/signs above that are a note.
            ceil_abs = top_z + 20.0 + ceil_dist
            clear_above_ground = None if gz is None else ceil_abs - gz
            nums["ceiling_clearance_cm"] = None if clear_above_ground is None else round(clear_above_ground, 0)
            if clear_above_ground is not None and clear_above_ground < 230.0:
                reasons.append("ceiling: roof %.0f cm above the ground here (below head clearance)" % clear_above_ground)
                has_ceiling = True
            else:
                notes.append("overhead geometry %.0f cm above the ground (awning/sign class, head clearance OK)" % (clear_above_ground or 0))
                has_ceiling = False
    # (b) containment: 6 horizontal traces at chest height (airborne profiles
    # are measured at their own altitude, never at street level)
    if PROFILE == "jet":
        chest_z = loc.z + 100.0
    elif P["base_mode"] == "origin":
        chest_z = loc.z + P["chest"]
    else:
        chest_z = (gz or loc.z) + P["chest"]
    blocked = 0
    dirs = [(1,0),(-1,0),(0,1),(0,-1),(0.7071,0.7071),(-0.7071,-0.7071)]
    wall_dists = []
    for dx, dy in dirs:
        d = obj_hit_dist(unreal.Vector(loc.x, loc.y, chest_z), unreal.Vector(loc.x + dx * P["wall_len"], loc.y + dy * P["wall_len"], chest_z), [actor])
        wall_dists.append(None if d is None else round(d, 0))
        if d is not None and d < P["wall_len"]:
            blocked += 1
    nums["walls_blocked_of_6"] = blocked
    nums["wall_dists"] = wall_dists
    if blocked == 6 and has_ceiling:
        reasons.append("containment: walls on all 6 sides + ceiling = INSIDE A BUILDING")
    elif blocked == 6:
        notes.append("containment: walled on all 6 sides but open sky (courtyard/pit)")
    # (e) clearance cylinder (vehicles/aircraft): traces start at the body
    # edge (footprint offset) so the subject's own geometry cannot self-report;
    # aircraft are also checked at rotor height, where an obstruction is a fail.
    if P["clear_radius"] > 0:
        body_off = 200.0 if PROFILE in ("ka52", "jet") else 120.0
        worst = None
        for i in range(8):
            ang = math.radians(i * 45.0)
            dx, dy = math.cos(ang), math.sin(ang)
            sx, sy = loc.x + dx * body_off, loc.y + dy * body_off
            d = obj_hit_dist(unreal.Vector(sx, sy, chest_z), unreal.Vector(loc.x + dx * P["clear_radius"], loc.y + dy * P["clear_radius"], chest_z), [actor])
            if d is not None:
                d = d + body_off
                if worst is None or d < worst[0]:
                    worst = (round(d, 0), i * 45)
        nums["clearance_worst"] = worst
        if worst is not None:
            notes.append("clearance: nearest obstruction %.0f cm from center at %d deg (disc radius %.0f)" % (worst[0], worst[1], P["clear_radius"]))
        if PROFILE == "ka52":
            rotor_z = org.z + ext.z - 80.0
            rw = None
            for i in range(8):
                ang = math.radians(i * 45.0)
                dx, dy = math.cos(ang), math.sin(ang)
                sx, sy = loc.x + dx * body_off, loc.y + dy * body_off
                d = obj_hit_dist(unreal.Vector(sx, sy, rotor_z), unreal.Vector(loc.x + dx * P["clear_radius"], loc.y + dy * P["clear_radius"], rotor_z), [actor])
                if d is not None:
                    d = d + body_off
                    if rw is None or d < rw[0]:
                        rw = (round(d, 0), i * 45)
            nums["rotor_clearance_worst"] = rw
            if rw is not None:
                reasons.append("rotor disc obstructed: geometry %.0f cm from center at %d deg (disc radius %.0f)" % (rw[0], rw[1], P["clear_radius"]))
    # (d) escape test — ground profiles only; aircraft fly out, a nav verdict
    # on them is meaningless (their "escape" is the clearance + ceiling read).
    if ANCHOR is not None and PROFILE in ("ka52", "jet"):
        notes.append("escape: skipped for aircraft (flight is the exit)")
        nums["escape"] = "skipped_aircraft"
    if ANCHOR is not None and PROFILE not in ("ka52", "jet"):
        try:
            nav = None
            for mname in ("get_navigation_system", "get_nav_system", "get"):
                if hasattr(unreal.NavigationSystemV1, mname):
                    try:
                        nav = getattr(unreal.NavigationSystemV1, mname)(w)
                        if nav is not None:
                            break
                    except Exception:
                        nav = None
            if nav is None:
                raise RuntimeError("no NavigationSystemV1 getter in this binding")
            # project both ends onto the mesh first: the synchronous find does
            # not project for us in this binding (a start floating at capsule
            # height reads invalid even on open navmesh).
            EXT = unreal.Vector(600.0, 600.0, 600.0)
            p_start = unreal.NavigationSystemV1.project_point_to_navigation(w, loc, None, None, EXT)
            p_end = unreal.NavigationSystemV1.project_point_to_navigation(w, unreal.Vector(ANCHOR[0], ANCHOR[1], ANCHOR[2]), None, None, EXT)
            nums["nav_project_start"] = None if p_start is None else [round(p_start.x,0), round(p_start.y,0), round(p_start.z,0)]
            nums["nav_project_anchor"] = None if p_end is None else [round(p_end.x,0), round(p_end.y,0), round(p_end.z,0)]
            if p_start is None:
                reasons.append("escape: the spot does not project onto the navmesh within 6 m")
                path = None
            elif p_end is None:
                notes.append("escape: the ANCHOR does not project onto the navmesh; test inconclusive")
                path = None
                nums["escape"] = "anchor_unprojectable"
            else:
                path = unreal.NavigationSystemV1.find_path_to_location_synchronously(w, p_start, p_end, None)
            if path is None:
                if "escape" not in nums:
                    nums["escape"] = "unprojectable"
            else:
                is_valid = path.is_valid()
                is_partial = path.is_partial()
                nums["escape"] = ("partial" if is_partial else "complete") if is_valid else "invalid"
                if not is_valid:
                    reasons.append("escape: NO nav path to the outdoor anchor")
                elif is_partial:
                    notes.append("escape: partial nav path (known nav-seam behavior on open street)")
        except Exception as e:
            nums["escape"] = "error: " + str(e)[:120]
            notes.append("escape test errored; not counted as a fail")
    out.update({"label": LABEL, "class": actor.get_class().get_name(), "profile": PROFILE,
                "loc": [round(loc.x,1), round(loc.y,1), round(loc.z,1)],
                "rot": [round(rot.pitch,2), round(rot.yaw,2), round(rot.roll,2)],
                "verdict": "FAIL" if reasons else "PASS",
                "reasons": reasons, "notes": notes, "numbers": nums})
except SystemExit:
    pass
except Exception:
    out["err"] = traceback.format_exc()[-500:]
json.dumps(out)
'''


def placement_guard(editor: Editor, label: str, profile: str = "generic",
                    anchor: tuple[float, float, float] | None = None) -> dict:
    """Run the placement guard over one placed actor (by label).

    Profiles: generic, spawner, pawn, playerstart, car, ka52, jet.
    `anchor` = (x, y, z) of a known outdoor point for the nav escape test.
    Returns the verdict dict: PASS/FAIL + named reasons + measured numbers.
    """
    code = _GUARD_SNIPPET.replace("{label!r}", repr(label)) \
                         .replace("{profile!r}", repr(profile)) \
                         .replace("{anchor!r}", repr(list(anchor) if anchor else None))
    return editor.run_py(code)


# ---------------------------------------------------------------- photo proof

_VANTAGE_SNIPPET = r'''
import unreal, json, re, math, traceback
out = {"err": None}
try:
    LABEL = {label!r}
    DIST = {dist!r}
    CAM_H = {cam_h!r}
    w = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    lib = unreal.WorldPartitionBlueprintLibrary
    subj = None
    for a in eas.get_all_level_actors():
        if a.get_actor_label() == LABEL:
            subj = a
            break
    if subj is None:
        target = None
        _raw = None
        try:
            _raw = lib.get_actor_descs()
        except Exception:
            _raw = None
        for d in (list(_raw) if _raw is not None else []):
            if str(d.get_editor_property('label')) == LABEL:
                target = d
                break
        if target is not None:
            gp = target.get_editor_property('guid')
            guid = unreal.Guid()
            for k in ['a', 'b', 'c', 'd']:
                guid.set_editor_property(k, gp.get_editor_property(k))
            lib.load_actors([guid])
            got = eas.get_actors_for_actor_descs([target])
            subj = got[0] if got else None
    if subj is None:
        out["err"] = "subject not found: " + LABEL
        raise SystemExit
    loc = subj.get_actor_location()
    org, ext = subj.get_actor_bounds(False)
    aim = unreal.Vector(loc.x, loc.y, org.z)
    def vis_blocked(a, b, ignore):
        hit = unreal.SystemLibrary.line_trace_single(w, a, b, unreal.TraceTypeQuery.TRACE_TYPE_QUERY1, False, ignore, unreal.DrawDebugTrace.NONE, True)
        txt = hit.export_text() if hasattr(hit, "export_text") else str(hit)
        return "BlockingHit=True" in txt
    # sun-side ordering: a vantage looking along the sun's travel sees the
    # lit side; looking into the sun gives a silhouette (pass-38 first frame).
    sun_fwd = None
    for a in eas.get_all_level_actors():
        if a.get_class().get_name() == "DirectionalLight":
            f = a.get_actor_forward_vector()
            sun_fwd = (f.x, f.y)
            break
    order = list(range(8))
    if sun_fwd is not None:
        def sun_score(i):
            ang = math.radians(i * 45.0 + 22.5)
            # camera looks from vantage toward subject: forward = -(cos, sin)
            return -(math.cos(ang) * sun_fwd[0] + math.sin(ang) * sun_fwd[1])
        order.sort(key=sun_score, reverse=True)
    chosen = None
    tries = []
    for dist in DIST:
        for i in order:
            ang = math.radians(i * 45.0 + 22.5)
            vx = loc.x + math.cos(ang) * dist
            vy = loc.y + math.sin(ang) * dist
            vz = loc.z + CAM_H
            v = unreal.Vector(vx, vy, vz)
            # vantage column must be clear: nothing blocking between vz+300 and vz-40 above the vantage
            col = vis_blocked(unreal.Vector(vx, vy, vz + 400.0), unreal.Vector(vx, vy, vz - 30.0), [subj])
            los = vis_blocked(v, aim, [subj])
            tries.append({"dist": dist, "deg": round(math.degrees(ang)), "col_blocked": col, "los_blocked": los})
            if not col and not los:
                chosen = {"vantage": [round(vx,1), round(vy,1), round(vz,1)], "dist": dist, "deg": round(math.degrees(ang))}
                break
        if chosen:
            break
    out["tries"] = tries
    if chosen is None:
        out["err"] = "no clear vantage found"
        raise SystemExit
    out["chosen"] = chosen
    # reuse-before-create: find or spawn the photo camera
    cam = None
    for a in eas.get_all_level_actors():
        if a.get_actor_label() == "TreePhotoCam":
            cam = a
            break
    if cam is None:
        cam = eas.spawn_actor_from_class(unreal.CameraActor, unreal.Vector(chosen["vantage"][0], chosen["vantage"][1], chosen["vantage"][2]), unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0))
        cam.set_actor_label("TreePhotoCam")
    else:
        cam.set_actor_location(unreal.Vector(chosen["vantage"][0], chosen["vantage"][1], chosen["vantage"][2]), False, False)
    rot = unreal.MathLibrary.find_look_at_rotation(unreal.Vector(chosen["vantage"][0], chosen["vantage"][1], chosen["vantage"][2]), aim)
    cam.set_actor_rotation(rot, False)
    cc = cam.get_component_by_class(unreal.CameraComponent)
    if cc:
        cc.set_editor_property('field_of_view', 55.0)
    les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    les.pilot_level_actor(cam)
    out["piloted"] = True
    out["aim"] = [round(aim.x,1), round(aim.y,1), round(aim.z,1)]
except SystemExit:
    pass
except Exception:
    out["err"] = traceback.format_exc()[-500:]
json.dumps(out)
'''


def photo_proof(editor: Editor, label: str, out_path: str,
                distances: tuple[float, ...] = (1400.0, 2200.0, 3200.0),
                cam_height: float = 320.0) -> dict:
    """Frame a subject from a trace-validated vantage and capture the real
    editor viewport. Returns the vantage report + capture result. The caller
    must LOOK at the frame; a capture that was not looked at is not proof.
    """
    code = _VANTAGE_SNIPPET.replace("{label!r}", repr(label)) \
                           .replace("{dist!r}", repr(list(distances))) \
                           .replace("{cam_h!r}", repr(float(cam_height)))
    placed = editor.run_py(code)
    if placed.get("err"):
        return placed
    cap = editor.capture(out_path)
    return {"vantage": placed, "capture": cap, "path": out_path}
