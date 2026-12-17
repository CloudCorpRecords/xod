#!/usr/bin/env python3
"""Unit tests for the Filming Director v1 pure logic (pack 0.2.0).
No editor needed: centroid math, blacklist shift, framing templates,
frustum centeredness, and the pixel-census gate on synthetic frames —
including the sunlit-orange false-positive guard for the red band.

Run:  .venv/bin/python tests/test_director_local.py
"""
import os
import sys

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "helpers"))

from PIL import Image, ImageDraw
from treebridge_helpers import director as D

FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


# --- centroid -------------------------------------------------------------
pawns = [
    {"x": -19600, "y": -2000, "z": 100, "faction": "RED", "alive": True},
    {"x": -19800, "y": -2200, "z": 100, "faction": "RED", "alive": True},
    {"x": -22000, "y": -3000, "z": 100, "faction": "BLUE", "alive": True},
    {"x": -21800, "y": -3200, "z": 100, "faction": "BLUE", "alive": True},
    {"x": -20750, "y": -2790, "z": 100, "faction": "RED", "alive": False},
]
cx, cy, cz, n, per = D.fight_centroid(pawns, [])
check("centroid counts alive only", n == 4)
check("centroid x is the alive mean", abs(cx - (-20800)) < 1, str(cx))
check("per-faction RED centroid", abs(per["RED"][0] - (-19700)) < 1 and per["RED"][3] == 2)
check("per-faction BLUE centroid", abs(per["BLUE"][1] - (-3100)) < 1 and per["BLUE"][3] == 2)

# --- blacklist shift (Small_City courtyard) --------------------------------
centroid_in = (-20750, -2790, 100)  # inside the black courtyard rect
fr = D.solve_framing(centroid_in, per, "smallcity")
ax, ay = fr["aim"][0], fr["aim"][1]
rect = D.VENUES["smallcity"]["blacklist"][0]
check("aim shifted OUT of the courtyard blacklist",
      not (rect[0] <= ax <= rect[2] and rect[1] <= ay <= rect[3]), f"aim=({ax:.0f},{ay:.0f})")
check("shift was logged as an adjustment", len(fr["adjustments"]) == 1)
check("default smallcity template is the proven low south oblique",
      fr["template"] == "low_south_oblique")
check("camera sits south of aim (offset -Y)", fr["camera"][1] < ay)

# --- citybattle framing ------------------------------------------------------
fr2 = D.solve_framing((-1000, -1500, 150), {}, "citybattle")
check("citybattle default template is canyon_end_west", fr2["template"] == "canyon_end_west")
check("citybattle camera west of aim", fr2["camera"][0] < fr2["aim"][0])
check("no blacklist adjustments in citybattle", fr2["adjustments"] == [])

# --- look rotation / centeredness -------------------------------------------
pitch, yaw = D.look_rotation((0, -4200, 2100), (0, 0, 100))
check("looking north = yaw 90", abs(yaw - 90) < 0.5, str(yaw))
check("looking down = negative pitch", pitch < -20, str(pitch))
check("centeredness 0 when target == aim",
      D.centeredness_deg((0, -4200, 2100), (0, 0, 100), (0, 0, 100)) < 0.01)
check("centeredness grows off-axis",
      D.centeredness_deg((0, -4200, 2100), (0, 0, 100), (3000, 0, 100)) > 20)

# --- pixel census -------------------------------------------------------------
def frame_with(rects, size=(640, 360), bg=(90, 95, 90)):
    img = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(img)
    for (x0, y0, x1, y1, col) in rects:
        d.rectangle([x0, y0, x1, y1], fill=col)
    return img

good = frame_with([
    (200, 120, 260, 240, (185, 30, 38)),    # RED skin block
    (380, 120, 440, 240, (90, 120, 175)),   # BLUE skin block
    (290, 260, 350, 300, (110, 28, 26)),    # blood pool
])
st = D.frame_census(good)
check("census sees RED", st["red_ok"], str(st))
check("census sees BLUE", st["blue_ok"], str(st))
check("census sees BLOOD", st["blood_ok"], str(st))

orange = frame_with([(200, 120, 320, 260, (205, 125, 45))])  # sunlit dev-block orange
st2 = D.frame_census(orange)
check("sunlit orange does NOT trip the red band", not st2["red_ok"], str(st2))

washed = frame_with([(200, 120, 320, 260, (115, 120, 132))])  # distant BLUE in sunset (v1.1 band)
stw = D.frame_census(washed)
check("washed-out distant BLUE trips the v1.1 blue band", stw["blue_ok"], str(stw))

empty = frame_with([])
st3 = D.frame_census(empty)
check("empty frame fails all bands", not (st3["red_ok"] or st3["blue_ok"] or st3["blood_ok"]))

# --- gate (motion-pair based) -------------------------------------------------
pair_good = {"motion_ok": True, "red_ok": True, "blue_ok": True,
             "moving_frac": 0.01, "red_frac_of_moving": 0.2, "blue_frac_of_moving": 0.2}
v = D.gate_verdict(pair_good, st, 5.0, 0)
check("gate GO on a good frame", v["go"], str(v))
v2 = D.gate_verdict({"motion_ok": False, "red_ok": False, "blue_ok": False,
                     "moving_frac": 0.0, "red_frac_of_moving": 0.0, "blue_frac_of_moving": 0.0},
                    st3, 5.0, 0)
check("gate NO-GO on empty frame with reasons", (not v2["go"]) and len(v2["reasons"]) >= 3)
v3 = D.gate_verdict(pair_good, st, 30.0, 5)
check("gate NO-GO when centroid off-center", not v3["go"])
v4 = D.gate_verdict(pair_good, {"blood_ok": False, "blood_frac": 0.0}, 5.0, 4)
check("gate accepts geometric blood when pixels are thin", v4["go"])

# --- motion pair census: the facade confound ----------------------------------
# frame A: sunlit orange facade (static) + soldiers at rest positions
fa = frame_with([
    (0, 0, 640, 360, (205, 125, 45)),       # full-frame orange facade color
    (200, 120, 260, 240, (185, 30, 38)),    # RED soldier
    (380, 120, 440, 240, (90, 120, 175)),   # BLUE soldier
], bg=(205, 125, 45))
# frame B: same facade, soldiers moved 25 px
fb = frame_with([
    (0, 0, 640, 360, (205, 125, 45)),
    (225, 120, 285, 240, (185, 30, 38)),
    (405, 120, 465, 240, (90, 120, 175)),
], bg=(205, 125, 45))
ps = D.frame_pair_census(fa, fb)
check("pair census: motion detected", ps["motion_ok"], str(ps))
check("pair census: RED movers found over a static orange facade", ps["red_ok"], str(ps))
check("pair census: BLUE movers found", ps["blue_ok"], str(ps))
ps_static = D.frame_pair_census(fa, fa)
check("pair census: identical frames = no motion", not ps_static["motion_ok"])

pair_dark = {"motion_ok": True, "red_ok": True, "blue_ok": False,
             "moving_frac": 0.01, "red_frac_of_moving": 0.30,
             "blue_frac_of_moving": 0.009, "dark_frac_of_moving": 0.267}
v5 = D.gate_verdict(pair_dark, st, 5.0, 0, venue="citybattle")
check("citybattle gate accepts dark movers as faction B (measured sunset model)", v5["go"], str(v5))
v6 = D.gate_verdict(pair_dark, st, 5.0, 0, venue="smallcity")
check("smallcity gate still requires the blue hue band", not v6["go"])

print()
if FAILS:
    print(f"{len(FAILS)} FAILURES: {FAILS}")
    sys.exit(1)
print("ALL DIRECTOR TESTS PASSED")
