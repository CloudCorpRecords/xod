"""Filming Director v1 — TreeWorld (the maintainer's suggestion, 2026-12-14 22:43 PT:
"you can actually update the code so that way you can make the filming even
easier for yourself since you can already kind of detect where everything is
around you").

What it does, in order, for any filming attempt:
1. TARGETING — the camera aims at the LIVE fight centroid computed from the
   battle census (alive pawns by faction + blood spots), never a fixed
   point. Re-aim between takes as the fight moves.
2. FRAMING SOLVER — picks altitude/angle/distance from proven templates,
   with a hard BLACKLIST of known-bad geometry per venue (rectangles whose
   floor fails from above). If the centroid sits inside a blacklist rect,
   the aim point is shifted out of the rect toward the opposing faction's
   centroid (the fight's other pole) plus a margin, and the shift is logged.
3. PRE-TAKE VERIFICATION GATE — before a take rolls, sample frames are
   checked programmatically: both factions' skin colors present in frame
   (pixel census, hue bands below), blood present (pixel census OR blood
   spots geometrically inside the frustum), and the fight centroid inside
   the middle of the frame (geometric angle test). Fail -> reposition with
   the next template and re-check. No more 52-second takes of facades.
4. DETERMINISTIC CAPTURE ONLY — the take itself is captured through a
   SceneCapture2D render target on the camera rig (export per frame).
   The editor/game viewport race of the `shot` console route (Pass 27:
   ~50-60% editor frames in two takes) is banned for deliverables; the
   render-target route has no viewport in the path at all.

Honest limits of the in-frame test (stated, not hidden):
- The pixel census keys on the kit skins' hue bands (RED crimson, BLUE
  steel-blue) and dark blood red. Warm sunset light shifts hues; sunlit
  orange props sit near the red band, so the red band is set tight
  (R-G>85) — a distant or backlit soldier can fall under threshold. The
  gate therefore errs toward NO-GO/reposition, and a take only rolls on
  GO; the human-looked contact sheet remains the final verdict.
- MEASURED (Pass 27, on the proven CityBattle menu frame): the STATIC
  census alone is not discriminative in CityBattle's sunset — the lit
  Kowloon facade floods the red band (frac 0.228) and the blood band
  (0.127) with zero soldiers counted. The gate's primary test is
  therefore the MOTION census (frame_pair_census): soldiers move,
  buildings don't. Hue fractions are computed over MOVING pixels only,
  which removes the static-facade confound by construction. The static
  census survives only as the blood signal's weak half (blood decals are
  static; the geometric blood-in-frustum count is the strong half).
- The census proves "soldiers of both colors + blood are in frame", not
  "the shot is beautiful". Framing quality still comes from the templates,
  which encode the angles that read well in Pass 26/27 evidence.
- Blood pixel census is the weakest signal (small dark decals); the gate
  accepts geometric blood-in-frustum as an alternative pass.
"""
from __future__ import annotations

import math

# --------------------------------------------------------------------------
# venue config — extend per venue as new bad geometry is proven
# blacklist rects: (min_x, min_y, max_x, max_y, name) in world cm
# --------------------------------------------------------------------------
VENUES = {
    "smallcity": {
        "blacklist": [
            (-21350, -3450, -20150, -2150,
             "black courtyard block (VT floor renders pitch black from above, Pass 27)"),
        ],
        "templates": ["low_south_oblique", "high_oblique", "street_level"],
    },
    "citybattle": {
        "blacklist": [],
        "templates": ["canyon_end_west", "high_oblique", "low_south_oblique"],
        # measured on adapted captures (Pass 27): in this venue's sunset the
        # BLUE faction reads near-black (blue band only 0.9% of movers) while
        # dark movers are 26.7% — the shadow-side faction signature.
        "gate": {"faction_b": "blue_or_dark", "dark_min": 0.08},
    },
}

# template: (offset_from_aim_cm, drift_cm_over_take or None)
TEMPLATES = {
    # the one Small_City angle that read well in Pass 27 (south side, low,
    # looking north at the sunlit facade + stoop street)
    "low_south_oblique": {"offset": (0, -4200, 2100), "drift": (-1400, 0, -150)},
    # CityBattle proven geometry: camera INSIDE the canyon looking east
    # along the battle street (menu backdrop capture, Pass 27). Altitude
    # stays below the rooflines (~17 m): the Pass 27 first-use run proved
    # that oblique angles from outside/above the canyon see only rooftops
    # (attempts 1-2 censused ~zero colored movers; the gate refused both).
    "canyon_end_west": {"offset": (-3800, 0, 1600), "drift": (900, 0, -120)},
    "high_oblique": {"offset": (2600, -3400, 3400), "drift": (-800, 600, -200)},
    "street_level": {"offset": (-1800, -1200, 350), "drift": (500, 0, 0)},
}

# pixel-census thresholds (fractions of the central-70% sample region)
RED_MIN_FRAC = 0.0006
BLUE_MIN_FRAC = 0.0006
BLOOD_MIN_FRAC = 0.0002
CENTER_MAX_ANGLE_DEG = 16.0  # centroid within this angle of camera forward


# --------------------------------------------------------------------------
# targeting
# --------------------------------------------------------------------------
def fight_centroid(pawns, blood):
    """pawns: [{x,y,z,faction,alive}]; blood: [(x,y,z)].
    Returns (cx, cy, cz, n_alive, {faction: (fx, fy, fz, n)}).
    Centroid = mean of alive pawns; with <4 alive, blood spots blend in at
    half weight (a dying fight still aims at where it was)."""
    alive = [p for p in pawns if p.get("alive", True)]
    per = {}
    for p in alive:
        f = p.get("faction", "?")
        acc = per.setdefault(f, [0.0, 0.0, 0.0, 0])
        acc[0] += p["x"]; acc[1] += p["y"]; acc[2] += p["z"]; acc[3] += 1
    per_out = {f: (a[0] / a[3], a[1] / a[3], a[2] / a[3], a[3]) for f, a in per.items()}
    if not alive:
        if blood:
            n = len(blood)
            return (sum(b[0] for b in blood) / n, sum(b[1] for b in blood) / n,
                    sum(b[2] for b in blood) / n, 0, per_out)
        return (0.0, 0.0, 0.0, 0, per_out)
    w = 1.0
    sx = sum(p["x"] for p in alive); sy = sum(p["y"] for p in alive); sz = sum(p["z"] for p in alive)
    n = float(len(alive))
    if len(alive) < 4 and blood:
        bw = 0.5 * len(blood)
        sx += 0.5 * sum(b[0] for b in blood); sy += 0.5 * sum(b[1] for b in blood)
        sz += 0.5 * sum(b[2] for b in blood); n += bw
    return (sx / n, sy / n, sz / n, len(alive), per_out)


def _in_rect(x, y, rect):
    return rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]


def solve_framing(centroid, per_faction, venue, template_name=None):
    """Returns {template, aim, camera, drift, adjustments[]}.
    Aim starts at the fight centroid; if it sits inside a blacklist rect it
    is shifted out toward the opposing pole (the other faction's centroid,
    or the rect's south edge if factions are unknown) + 600 cm margin."""
    cfg = VENUES[venue]
    order = [template_name] if template_name else list(cfg["templates"])
    cx, cy, cz = centroid
    aim = [cx, cy, cz]
    adjustments = []
    for rect in cfg["blacklist"]:
        if _in_rect(aim[0], aim[1], rect):
            # direction: toward the farthest faction centroid from rect center
            rcx, rcy = (rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0
            best, bestd = None, -1.0
            for f, (fx, fy, fz, n) in per_faction.items():
                d = math.hypot(fx - rcx, fy - rcy)
                if d > bestd:
                    best, bestd = (fx, fy), d
            if best is None:
                best = (rcx, rect[1] - 1000.0)  # fall back: south edge
            vx, vy = best[0] - rcx, best[1] - rcy
            ln = math.hypot(vx, vy) or 1.0
            vx, vy = vx / ln, vy / ln
            # walk from the aim point along v until outside the rect, +600
            t = 0.0
            while _in_rect(aim[0] + vx * t, aim[1] + vy * t, rect) and t < 20000:
                t += 100.0
            aim[0] += vx * (t + 600.0); aim[1] += vy * (t + 600.0)
            adjustments.append(
                f"aim shifted out of blacklist '{rect[4]}' by {t + 600.0:.0f} cm toward {best}")
    for name in order:
        tpl = TEMPLATES[name]
        ox, oy, oz = tpl["offset"]
        cam = (aim[0] + ox, aim[1] + oy, aim[2] + oz)
        return {"template": name, "aim": tuple(aim), "camera": cam,
                "drift": tpl["drift"], "adjustments": adjustments}
    raise ValueError("no template available")


def look_rotation(cam, aim):
    """(pitch_deg, yaw_deg) for a camera at cam looking at aim (UE axes:
    +X east, +Y north on the map, +Z up; yaw around Z from +X, pitch down
    negative). Matches the (pitch, yaw) the rig placement code consumes."""
    dx, dy, dz = aim[0] - cam[0], aim[1] - cam[1], aim[2] - cam[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, math.hypot(dx, dy)))
    return (pitch, yaw)


def centeredness_deg(cam, aim, target):
    """Angle between the camera's view direction (cam->aim) and the
    direction to the fight centroid. Small = centroid mid-frame."""
    def vec(a, b):
        return (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    def ang(u, v):
        du = math.sqrt(sum(c * c for c in u)) or 1.0
        dv = math.sqrt(sum(c * c for c in v)) or 1.0
        c = sum(u[i] * v[i] for i in range(3)) / (du * dv)
        return math.degrees(math.acos(max(-1.0, min(1.0, c))))
    return ang(vec(cam, aim), vec(cam, target))


# --------------------------------------------------------------------------
# pre-take verification gate (pixel census)
# --------------------------------------------------------------------------
def frame_census(image):
    """image: PIL Image (RGB). Census over the central 70% of the frame.
    Returns {red_frac, blue_frac, blood_frac, red_ok, blue_ok, blood_ok}.
    Hue bands (see module docstring for the honest limits):
      RED skin:  R>120, R-G>85, R-B>85     (tight vs sunlit orange props)
      BLUE skin: B>70,  B-R>10, B-G>4      (steel-blue kit skin; relaxed in v1.1 after the Pass 27 first use measured washed-out blue at range in sunset)
      BLOOD:     45<R<150, G<55, B<55, R-G>25 (dark decal red)"""
    w, h = image.size
    x0, x1 = int(w * 0.15), int(w * 0.85)
    y0, y1 = int(h * 0.15), int(h * 0.85)
    region = image.crop((x0, y0, x1, y1)).convert("RGB")
    px = region.getdata()
    total = len(px)
    red = blue = blood = 0
    for r, g, b in px:
        if r > 120 and r - g > 85 and r - b > 85:
            red += 1
        elif b > 70 and b - r > 10 and b - g > 4:
            blue += 1
        elif 45 < r < 150 and g < 55 and b < 55 and r - g > 25:
            blood += 1
    out = {"red_frac": red / total, "blue_frac": blue / total, "blood_frac": blood / total}
    out["red_ok"] = out["red_frac"] >= RED_MIN_FRAC
    out["blue_ok"] = out["blue_frac"] >= BLUE_MIN_FRAC
    out["blood_ok"] = out["blood_frac"] >= BLOOD_MIN_FRAC
    return out


def frame_pair_census(image_a, image_b, motion_delta=28):
    """Motion census: soldiers move, buildings don't. Computes the moving
    pixel mask between two frames ~1-2 s apart and censuses hue bands over
    MOVING pixels only. Returns {moving_frac, red_frac_of_moving,
    blue_frac_of_moving, red_ok, blue_ok, motion_ok}.
    Thresholds: movers must be >= 0.05% of the frame (a live fight
    guarantees movers), and each faction >= 1.2% of the moving pixels."""
    a = image_a.convert("RGB")
    b = image_b.convert("RGB")
    if a.size != b.size:
        b = b.resize(a.size)
    w, h = a.size
    x0, x1 = int(w * 0.15), int(w * 0.85)
    y0, y1 = int(h * 0.15), int(h * 0.85)
    pa = a.crop((x0, y0, x1, y1)).getdata()
    pb = b.crop((x0, y0, x1, y1)).getdata()
    total = len(pa)
    moving = red = blue = dark = 0
    for (r1, g1, b1), (r2, g2, b2) in zip(pa, pb):
        if max(abs(r1 - r2), abs(g1 - g2), abs(b1 - b2)) <= motion_delta:
            continue
        moving += 1
        r, g, b = r2, g2, b2
        if r > 120 and r - g > 85 and r - b > 85:
            red += 1
        elif b > 70 and b - r > 10 and b - g > 4:
            blue += 1
        if r < 95 and g < 95 and b < 95:
            dark += 1
    out = {"moving_frac": moving / total,
           "red_frac_of_moving": (red / moving) if moving else 0.0,
           "blue_frac_of_moving": (blue / moving) if moving else 0.0,
           "dark_frac_of_moving": (dark / moving) if moving else 0.0}
    out["motion_ok"] = out["moving_frac"] >= 0.0005
    out["red_ok"] = out["red_frac_of_moving"] >= 0.012
    out["blue_ok"] = out["blue_frac_of_moving"] >= 0.012
    return out


def gate_verdict(pair_stats, static_stats, centroid_angle_deg, blood_spots_in_frustum,
                 venue="smallcity"):
    """GO only when: both factions present among MOVING pixels, real motion
    exists, blood present (static pixels OR geometric frustum count >= 3),
    and the centroid sits mid-frame. The faction-B test follows the venue
    gate profile: 'blue' (hue band) everywhere, except venues whose sunset
    makes the second faction read near-black (citybattle: blue OR dark)."""
    reasons = []
    if not pair_stats["motion_ok"]:
        reasons.append(f"no motion (moving_frac {pair_stats['moving_frac']:.5f}) — battle not live in frame")
    if not pair_stats["red_ok"]:
        reasons.append(f"RED movers not in frame (frac of moving {pair_stats['red_frac_of_moving']:.3f} < 0.012)")
    profile = VENUES.get(venue, {}).get("gate", {})
    if profile.get("faction_b") == "blue_or_dark":
        dark = pair_stats.get("dark_frac_of_moving", 0.0)
        if not (pair_stats["blue_ok"] or dark >= profile.get("dark_min", 0.08)):
            reasons.append(f"BLUE/dark movers not in frame (blue {pair_stats['blue_frac_of_moving']:.3f}, dark {dark:.3f} < {profile.get('dark_min', 0.08)})")
    elif not pair_stats["blue_ok"]:
        reasons.append(f"BLUE movers not in frame (frac of moving {pair_stats['blue_frac_of_moving']:.3f} < 0.012)")
    if not (static_stats["blood_ok"] or blood_spots_in_frustum >= 3):
        reasons.append(f"no blood evidence (static frac {static_stats['blood_frac']:.5f}, geo {blood_spots_in_frustum})")
    if centroid_angle_deg > CENTER_MAX_ANGLE_DEG:
        reasons.append(f"centroid off-center ({centroid_angle_deg:.1f} deg > {CENTER_MAX_ANGLE_DEG})")
    return {"go": not reasons, "reasons": reasons}
