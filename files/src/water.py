"""Water volumes for the Source movement code: every BSP brush with CONTENTS_WATER (0x20) or CONTENTS_SLIME (0x10),
world brushes and brush entities alike (func_water_analog, func_water ...), as exact convex volumes.

    module_source(bc, entity_rows) -> Luau source of the SourceWater ModuleScript (or None when the map has no water)

SourceWater = { Version = 1, Brushes = { { Min = Vector3, Max = Vector3, Planes = "nx,ny,nz,d;...", Contents = n,
                                         Entity = "<hammerid>" | nil }, ... } }
Roblox space, studs. A point p is inside a brush when n . p <= d for every plane (the brush's own sides, bevels left
out: they never cut the volume). Collision.WaterVolumes reads it; water never goes into SourceCollision (solid)."""
import numpy as np

import bspcollision

WATER_MASK = 0x20 | 0x10  # CONTENTS_WATER | CONTENTS_SLIME


def _brush_owner(bc, entity_rows):
    """brush index -> (entity id or None, Source origin offset) for brushes of brush entities."""
    owner = {}
    for r in entity_rows:
        m = r.get("model", "")
        if not m.startswith("*"):
            continue
        mi = int(m[1:])
        if mi <= 0 or mi >= len(bc["models"]):
            continue
        try:
            o = np.array([float(x) for x in (r.get("origin") or "0 0 0").split()[:3]], dtype=np.float64)
        except ValueError:
            o = np.zeros(3)
        eid = r.get("hammerid") or f"e{r.get('_index', mi)}"
        for b in bspcollision.model_brushes(bc, mi):
            owner[b] = (eid, o)
    return owner


def volumes(bc, entity_rows):
    owner = _brush_owner(bc, entity_rows)
    out = []
    for i, br in enumerate(bc["brushes"]):
        contents = int(br["contents"])
        if not contents & WATER_MASK:
            continue
        eid, o = owner.get(i, (None, np.zeros(3)))
        planes, lo, hi = [], [-1e9] * 3, [1e9] * 3
        for sd in bc["sides"][int(br["first"]):int(br["first"]) + int(br["num"])]:
            if sd["bevel"]:
                continue
            n = bc["planes"]["n"][int(sd["plane"])].astype(np.float64)
            d = float(bc["planes"]["d"][int(sd["plane"])]) + float(np.dot(n, o))
            for k in range(3):
                if n[k] == 1.0:
                    hi[k] = min(hi[k], d)
                elif n[k] == -1.0:
                    lo[k] = max(lo[k], -d)
            rn = (-n[0], n[2], n[1])
            planes.append("%.5f,%.5f,%.5f,%.4f" % (rn[0], rn[1], rn[2], d / 16.0))
        if min(hi[k] - lo[k] for k in range(3)) <= 0 or max(abs(x) for x in lo + hi) > 1e8:
            continue
        # Source box -> Roblox box: x' = -x, y' = z, z' = y
        rmin = (-hi[0] / 16, lo[2] / 16, lo[1] / 16)
        rmax = (-lo[0] / 16, hi[2] / 16, hi[1] / 16)
        out.append({"min": rmin, "max": rmax, "planes": ";".join(planes), "contents": contents, "entity": eid})
    return out


def module_source(bc, entity_rows):
    vols = volumes(bc, entity_rows)
    if not vols:
        return None, 0
    v3 = lambda t: "Vector3.new(%.4f, %.4f, %.4f)" % t
    lines = ["-- SourceWater: the map's water brushes (CONTENTS_WATER / CONTENTS_SLIME), exact convex volumes in Roblox space.",
             "-- Written by tools/bsp_converter (water.py); read by Source.Collision.WaterVolumes. Not collision.",
             "return { Version = 1, Brushes = {"]
    for v in vols:
        ent = ', Entity = "%s"' % v["entity"] if v["entity"] else ""
        lines.append('\t{ Min = %s, Max = %s, Planes = "%s", Contents = %d%s },' % (
            v3(v["min"]), v3(v["max"]), v["planes"], v["contents"], ent))
    lines.append("} }")
    return "\n".join(lines) + "\n", len(vols)
