"""world_snapshot + placement_diff (pass 38 supporting tools).

world_snapshot: one call, the state a lane needs at a step boundary —
editor health (via the recovery tools' editor_state), Crash Bell state
(bell.log tail, read on the Razer side by the caller), and the current
level's placement census from actor descs (spawners by faction prefix,
aircraft, player starts). Live pawn census / corpse count / crime scores
exist only inside a PIE session; the snapshot says so instead of faking
them (the Director's PIE census is the route for those).

placement_diff: checkpoint a level's actor census (label -> class, loc,
rot) from descs and diff two checkpoints. Catches save-reverts and drift
(the pass-35 failure mode: fixes that silently did not persist) by
read-back instead of by eye.
"""

from __future__ import annotations

import json

from .editor import Editor

_CENSUS_SNIPPET = r'''
import unreal, json
lib = unreal.WorldPartitionBlueprintLibrary
les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
out = {"level": None, "actors": {}}
try:
    w = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    out["level"] = w.get_path_name() if w else None
except Exception:
    pass
_raw_descs = None
try:
    _raw_descs = lib.get_actor_descs()
except Exception:
    _raw_descs = None
if _raw_descs is not None:
    for d in list(_raw_descs):
        lbl = str(d.get_editor_property('label'))
        path = str(d.get_editor_property('actor_path'))
        b = d.get_editor_property('bounds')
        out["actors"][lbl] = {"cls": path.split(':')[-1].rsplit('_UAID', 1)[0],
                              "bc": [round((b.min.x+b.max.x)/2, 1), round((b.min.y+b.max.y)/2, 1), round((b.min.z+b.max.z)/2, 1)],
                              "bmin": [round(b.min.x,1), round(b.min.y,1), round(b.min.z,1)],
                              "bmax": [round(b.max.x,1), round(b.max.y,1), round(b.max.z,1)]}
else:
    # Non-World-Partition level (pass 41 / L128 fix): no desc census exists;
    # fall back to the loaded-actor census with the same output shape.
    out["non_wp_fallback"] = True
    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    for a in eas.get_all_level_actors():
        lbl = a.get_actor_label()
        org, ext = a.get_actor_bounds(False)
        out["actors"][lbl] = {"cls": a.get_class().get_path_name().split(':')[-1].rsplit('_UAID', 1)[0],
                              "bc": [round(org.x, 1), round(org.y, 1), round(org.z, 1)],
                              "bmin": [round(org.x-ext.x,1), round(org.y-ext.y,1), round(org.z-ext.z,1)],
                              "bmax": [round(org.x+ext.x,1), round(org.y+ext.y,1), round(org.z+ext.z,1)]}
json.dumps(out)
'''


def level_census(editor: Editor) -> dict:
    """Full desc census of the currently loaded WP level."""
    return editor.run_py(_CENSUS_SNIPPET)


def world_snapshot(editor: Editor) -> dict:
    """Editor-side world snapshot. PIE-only numbers are reported as such."""
    census = level_census(editor)
    actors = census.get("actors", {})
    spawners: dict[str, int] = {}
    aircraft = []
    starts = 0
    cars = 0
    for lbl, a in actors.items():
        cls = a["cls"]
        if "Spawner" in cls:
            key = "spawner"
            for tag in ("RED", "BLUE", "GREEN", "GOLD", "POLICE", "ZOMBIE"):
                if tag in lbl.upper():
                    key = tag
                    break
            spawners[key] = spawners.get(key, 0) + 1
        elif "PlayerStart" in cls:
            starts += 1
        elif "Ka52" in cls or "F15" in cls or "Jet" in lbl:
            aircraft.append(lbl)
        elif "TemplateActor" in cls:
            cars += 1  # all merged donor templates, buildings included
    return {
        "level": census.get("level"),
        "desc_count": len(actors),
        "spawners_by_faction": spawners,
        "player_starts": starts,
        "aircraft": aircraft,
        "template_actors_all_kinds": cars,
        "pie_only": "live pawn census, corpse count and crime scores require a PIE session (Director census route); not sampled from the editor",
    }


def placement_diff(before: dict, after: dict,
                   move_tol_cm: float = 5.0) -> dict:
    """Diff two level_census() results (their 'actors' dicts or full census).

    A bounds-center move beyond tolerance counts as moved; bounds are used
    because descs carry no transform, and a bounds shift is exactly what a
    save-revert or an accidental drag looks like.
    """
    a = before.get("actors", before)
    b = after.get("actors", after)
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    moved = []
    for lbl in sorted(set(a) & set(b)):
        ca, cb = a[lbl]["bc"], b[lbl]["bc"]
        dist = sum((ca[i] - cb[i]) ** 2 for i in range(3)) ** 0.5
        if dist > move_tol_cm:
            moved.append({"label": lbl, "from": ca, "to": cb, "dist_cm": round(dist, 1)})
    return {"added": added, "removed": removed, "moved": moved,
            "counts": {"before": len(a), "after": len(b)}}
