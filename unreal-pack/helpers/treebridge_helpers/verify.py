"""Verification helpers — the read-back-and-assert layer.

Editor-side helpers build Python snippets from routes PROVEN on the TreeWorld
proving ground (registry ids in each docstring). Local helpers (compile-log
scan, heightmap census) run anywhere and are unit-tested in tests/.

PACK-ONLY: `compile_log_scan` and `heightmap_census` have NO counterpart in
the proving-ground originals (p9_lib.py has no such functions) — they are
clean-room implementations of the registry recipes (L6 / D8), written for
this pack. Confirmed by the Pass 14 G3 diff; see docs/SYNC-GAPS.md.
"""
from __future__ import annotations

import glob
import os
import re

from .editor import Editor

# ---------------------------------------------------------------------------
# Local helpers (no editor needed)
# ---------------------------------------------------------------------------

def compile_log_scan(log_path: str) -> dict:
    """Scan an editor log for material compile failures (registry L6). PACK-ONLY.

    A cross-project asset copy is not done when file counts match — it is done
    when the new session's log has ZERO 'Failed to compile' lines. A failed
    compile renders the default gray material and looks like a texture bug.
    """
    with open(log_path, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    failures = [ln for ln in lines if "Failed to compile" in ln]
    return {
        "ok": len(failures) == 0,
        "log": log_path,
        "failure_count": len(failures),
        "failures": failures[:50],
    }


def find_latest_editor_log(project_dir: str) -> str | None:
    """Newest Saved/Logs/*.log under a UE project dir (the post-restart session log)."""
    candidates = glob.glob(os.path.join(project_dir, "Saved", "Logs", "*.log"))
    if not candidates:
        return None
    return max(candidates, key=os.path.getmtime)


def heightmap_census(heights: list[list[float]], threshold_m: float = 4.0) -> dict:
    """Adjacent-sample cliff census for generated heightmaps (registry D8). PACK-ONLY.

    Sampled values can all look sane while a hard mask edge bakes a cliff into
    the terrain (TreeWorld pass 1: max step 166.5 m, 701 steps > 4 m; healthy
    terrain after the D9 smoothstep fix: max 2.28 m, 0 steps over). Verify
    derivatives, not just values. `heights` is a row-major grid in meters.
    """
    max_step = 0.0
    over = 0
    samples = 0
    rows = len(heights)
    for r in range(rows):
        cols = len(heights[r])
        for c in range(cols):
            if c + 1 < cols:
                d = abs(heights[r][c + 1] - heights[r][c])
                samples += 1
                max_step = max(max_step, d)
                over += d > threshold_m
            if r + 1 < rows and c < len(heights[r + 1]):
                d = abs(heights[r + 1][c] - heights[r][c])
                samples += 1
                max_step = max(max_step, d)
                over += d > threshold_m
    return {
        "ok": over == 0,
        "max_step_m": round(max_step, 3),
        "steps_over_threshold": over,
        "threshold_m": threshold_m,
        "adjacent_pairs_checked": samples,
    }


# ---------------------------------------------------------------------------
# Editor-side helpers (snippets from proven routes)
# ---------------------------------------------------------------------------

_GROUNDED_SNIPPET = r'''
import json, re, unreal
label = {label!r}
out = {{"ok": False, "label": label}}
actors = unreal.EditorLevelLibrary.get_all_level_actors()
actor = next((a for a in actors if a.get_actor_label() == label), None)
if actor is None:
    out["error"] = "actor not found among LOADED editor actors (registry D10: absence proves nothing for unloaded WP cells)"
else:
    world = unreal.EditorLevelLibrary.get_editor_world()
    loc = actor.get_actor_location()
    origin, extent = actor.get_actor_bounds(False)
    base_z = origin.z - extent.z
    start = unreal.Vector(loc.x, loc.y, base_z + 500.0)
    end = unreal.Vector(loc.x, loc.y, base_z - 5000.0)
    hit = unreal.SystemLibrary.line_trace_single(world, start, end, unreal.TraceTypeQuery.TRACE_TYPE_QUERY1, False, [actor], unreal.DrawDebugTrace.NONE, True)
    # HitResult fields are protected in this build (registry K5/D1):
    # parse BlockingHit + ImpactPoint from export_text, the Pass 11 proven route.
    txt = hit.export_text() if hasattr(hit, "export_text") else str(hit)
    if "BlockingHit=True" not in txt:
        out["error"] = "no blocking ground hit below actor"
    else:
        m = re.search(r"ImpactPoint=\(X=([-\d.]+),Y=([-\d.]+),Z=([-\d.]+)\)", txt)
        if not m:
            out["error"] = "could not parse ImpactPoint from hit"
            out["hit_text_head"] = txt[:200]
        else:
            ground_z = float(m.group(3))
            gap = base_z - ground_z
            out.update({{"ok": abs(gap) <= {tol!r}, "ground_gap_cm": round(gap, 2),
                        "ground_z": ground_z, "actor_base_z": base_z}})
json.dumps(out)
'''


def verify_actor_grounded(editor: Editor, label: str, tolerance_cm: float = 5.0) -> dict:
    """Trace-grounded placement check (registry D1): never trust a guessed Z.

    Returns the measured gap between the actor's bounds base and traced ground.
    `ok` is True only when |gap| <= tolerance_cm.
    """
    code = _GROUNDED_SNIPPET.format(label=label, tol=float(tolerance_cm))
    return editor.run_py(code)


_CENSUS_SNIPPET = r'''
import json, unreal
class_filter = {cls!r}
label_filter = {lbl!r}
out = []
for a in unreal.EditorLevelLibrary.get_all_level_actors():
    cls = a.get_class().get_name()
    lbl = a.get_actor_label()
    if class_filter and class_filter.lower() not in cls.lower():
        continue
    if label_filter and label_filter.lower() not in lbl.lower():
        continue
    loc = a.get_actor_location()
    out.append({{"label": lbl, "class": cls, "location": {{"x": loc.x, "y": loc.y, "z": loc.z}}}})
json.dumps({{"ok": True, "count": len(out), "actors": out,
            "loaded_only": True,
            "note": "editor census lists LOADED actors only (registry D10); use actor descs for existence checks"}})
'''


def census_actors(editor: Editor, class_filter: str = "", label_filter: str = "") -> dict:
    """Editor actor census as JSON (seed of TreeBridge verb CensusActors, registry A3/H4)."""
    code = _CENSUS_SNIPPET.format(cls=class_filter, lbl=label_filter)
    return editor.run_py(code)
