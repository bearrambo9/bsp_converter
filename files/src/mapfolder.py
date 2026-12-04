"""The playable map around the compiled data: everything Core.Maps, SourceTriggers, SpawnPoints and the game modes
read, built straight from the BSP's entity lump, so an imported package loads with no manual setup.

    Info (Configuration)      MapName, GameMode (from the map prefix), SpawnsT / SpawnsCT, Author
    ThumbnailCamera           menu view (behind and above the spawns)
    SpawnMarkers              Spawn_T_xx / Spawn_CT_xx / Spawn_Other_xx (SpawnMarker, Team), MapSpawn, VoidTrigger
    WeaponSpawns              weapon_* entities (SourceWeapon)
    Triggers                  trigger_push (PushSpeed / PushDirection / PushOnce), trigger_teleport (TeleportTarget /
                              TeleportYaw), trigger_multiple / trigger_once with outputs, func_button (ButtonTouch /
                              ButtonDamage / ButtonWait), all with SourceEntityId / SourceTargetName / SourceOutputs
    Collision                 Solid: moving / toggled brush entities as boxes (doors, func_brush, func_wall_toggle,
                              breakables, func_movelinear ...); Ladders: func_ladder. The static world is SourceCollision.
    EntityData (ModuleScript) door movement, buttons, env_entity_maker templates (Gameplay.SourceTriggers)
    SourceLightProbes         the BSP's per-leaf ambient light samples (viewmodel / character lighting)
    Lighting                  flat Roblox lighting: the BSP lighting is already baked into the meshes (no double lighting)

Coordinates: Source (x, y, z) -> Roblox (-x, z, y) / 16. Brush entities are their model's bounding box (exact for the
usual axis-aligned trigger / door / button brushes)."""
import base64
import math
import struct
from xml.sax.saxutils import escape

import numpy as np

MATERIAL = {"Plastic": 256, "SmoothPlastic": 272, "Concrete": 816, "Glass": 1568}

SOLID_ENTITIES = {"func_door", "func_door_rotating", "func_brush", "func_wall_toggle", "func_wall", "func_movelinear",
                  "func_breakable", "func_breakable_surf", "func_physbox", "func_physbox_multiplayer", "func_rotating",
                  "func_tracktrain", "func_train", "func_tanktrain", "func_rot_button"}
PROBE_CELL = 24  # studs: at most one light probe per cell
SPAWN_CLASSES = {"info_player_terrorist": "T", "info_player_counterterrorist": "CT", "info_player_start": "Other",
                 "info_player_teamspawn": "Other", "info_player_deathmatch": "Other"}


class Writer:
    def __init__(self):
        self.ref = 0

    def item(self, cls, name, props="", kids=""):
        self.ref += 1
        return (f'<Item class="{cls}" referent="RBXMF{self.ref}"><Properties><string name="Name">{escape(str(name))}</string>'
                f"{props}</Properties>{kids}</Item>")

    def folder(self, name, kids, attrs=None):
        return self.item("Folder", name, attributes(attrs) if attrs else "", "".join(kids))


def attributes(values):
    out = [struct.pack("<I", len(values))]
    for k, v in values.items():
        kb = k.encode()
        out.append(struct.pack("<I", len(kb)) + kb)
        if isinstance(v, bool):
            out.append(bytes([3, 1 if v else 0]))
        elif isinstance(v, (int, float)):
            out.append(bytes([6]) + struct.pack("<d", float(v)))
        elif isinstance(v, (list, tuple)) and len(v) == 3:
            out.append(bytes([0x11]) + struct.pack("<fff", *(float(x) for x in v)))
        else:
            sb = str(v).encode()
            out.append(bytes([2]) + struct.pack("<I", len(sb)) + sb)
    return f'<BinaryString name="AttributesSerialize">{base64.b64encode(b"".join(out)).decode()}</BinaryString>'


def cframe(c):
    keys = ["X", "Y", "Z", "R00", "R01", "R02", "R10", "R11", "R12", "R20", "R21", "R22"]
    return '<CoordinateFrame name="CFrame">' + "".join(f"<{k}>{v}</{k}>" for k, v in zip(keys, c)) + "</CoordinateFrame>"


def vec3(name, s):
    return f'<Vector3 name="{name}"><X>{s[0]}</X><Y>{s[1]}</Y><Z>{s[2]}</Z></Vector3>'


def look_cf(eye, target):
    f = [target[i] - eye[i] for i in range(3)]
    n = math.sqrt(sum(v * v for v in f)) or 1.0
    f = [v / n for v in f]
    if abs(f[1]) > 0.999:
        f = [0.0, math.copysign(0.999, f[1]), 0.0447]
    r = [-f[2], 0.0, f[0]]
    rn = math.sqrt(sum(v * v for v in r))
    r = [v / rn for v in r]
    u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]]
    rot = [r[0], u[0], -f[0], r[1], u[1], -f[1], r[2], u[2], -f[2]]
    return [round(v, 4) for v in eye] + [round(v, 6) for v in rot]


def part(w, name, c, size, collide=False, query=False, attrs=None, transparency=1, cls="Part"):
    size = [max(round(float(x), 4), 0.05) for x in size]
    props = (f'<bool name="Anchored">true</bool><bool name="CanCollide">{str(collide).lower()}</bool>'
             f'<bool name="CanQuery">{str(query).lower()}</bool><bool name="CanTouch">false</bool><bool name="CastShadow">false</bool>'
             f'<float name="Transparency">{transparency}</float><token name="Material">816</token>'
             f'{cframe(c)}{vec3("size", size)}{attributes(attrs) if attrs else ""}')
    return w.item(cls, name, props)


def rbx(v):
    return [round(-v[0] / 16.0, 4), round(v[2] / 16.0, 4), round(v[1] / 16.0, 4)]


def rbx_dir(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [round(-v[0] / n, 6), round(v[2] / n, 6), round(v[1] / n, 6)]


def vec(s, default="0 0 0"):
    try:
        return [float(x) for x in (s or default).split()[:3]]
    except ValueError:
        return [0.0, 0.0, 0.0]


def angles_dir(angles):
    p, y, _ = (vec(angles) + [0, 0, 0])[:3]
    p, y = math.radians(p), math.radians(y)
    return [math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), -math.sin(p)]


def outputs_attr(row):
    out = []
    for k, v in row.get("outputs", []):
        f = (v.split(",") + ["", "", "", "0", "-1"])[:5]
        out.append("|".join([k] + [x.replace("|", "/").replace(";", ",") for x in f]))
    return ";".join(out)


def model_box(bsp, row):
    """(centre, size) in Roblox studs of a brush entity's model, or None."""
    m = row.get("model", "")
    if not m.startswith("*"):
        return None
    mi = int(m[1:])
    if mi <= 0 or mi >= len(bsp.models):
        return None
    md = bsp.models[mi]
    o = vec(row.get("origin"))
    lo = [float(md["mins"][i]) + o[i] for i in range(3)]
    hi = [float(md["maxs"][i]) + o[i] for i in range(3)]
    centre = [(lo[i] + hi[i]) / 2 for i in range(3)]
    size = [hi[i] - lo[i] for i in range(3)]
    return rbx(centre), [abs(size[0]) / 16, abs(size[2]) / 16, abs(size[1]) / 16]


def io_attrs(row):
    cls = row.get("classname", "")
    a = {"SourceEntityId": str(row.get("hammerid") or f"e{row.get('_index', 0)}"), "SourceEntity": cls,
         # one key per BSP entity (entity lump index): hammer ids are not unique in every map (surf_ski_2_go: the
         # start-disabled jail push and two ordinary boosters share 974); Source.Entities.Triggers groups by EntityKey
         "EntityKey": f"e{row.get('_index', 0)}"}
    if row.get("targetname"):
        a["SourceTargetName"] = row["targetname"]
    outs = outputs_attr(row)
    if outs:
        a["SourceOutputs"] = outs
    if row.get("StartDisabled") == "1":
        a["StartDisabled"] = True
    flags = int(float(row.get("spawnflags") or 0))
    if cls == "func_button":
        a["ButtonTouch"] = bool(flags & 256)
        a["ButtonDamage"] = bool(flags & (512 | 1024 | 256))  # game choice: use / touch buttons can be shot too
        a["ButtonWait"] = float(row.get("wait") or 1)
    elif cls.startswith("trigger_"):
        a["TriggerWait"] = -1.0 if cls == "trigger_once" else float(row.get("wait") or 0.2)
        # timer zone keyvalues (Momentum Mod's trigger_momentum_timer_* and similar): read by
        # ReplicatedStorage.Gameplay.TimerZoneDetect (personal records)
        for key in ("zone_number", "stage_number", "checkpoint_number", "track_number"):
            if row.get(key) not in (None, ""):
                try:
                    a["Zone_" + key] = int(float(row[key]))
                except ValueError:
                    pass
    return a


def light_probes(bsp, exposure, linear_to_srgb8, decode_luxels):
    """Per-leaf ambient light cubes (LEAF_AMBIENT_INDEX / LEAF_AMBIENT_LIGHTING, LDR or HDR to match the faces),
    one sample per 8-stud cell. Returns (base64 blob, count); a sample = 3 x int16 position (studs x 4) + 6 x RGB8
    (sRGB, exposure applied): +X -X +Y -Y +Z -Z in Roblox axes."""
    idx_l, smp_l = (52, 56) if bsp.lighting_kind == "LDR" else (51, 55)
    idx, smp = bsp.lump(idx_l), bsp.lump(smp_l)
    if not idx or not smp:
        return "", 0
    leafs = np.frombuffer(bsp.lump(10), dtype=np.dtype([("contents", "<i4"), ("cluster", "<i2"), ("areaflags", "<i2"),
                                                         ("mins", "<i2", 3), ("maxs", "<i2", 3), ("rest", "V12")]))
    index = np.frombuffer(idx, dtype=np.dtype([("count", "<u2"), ("first", "<u2")]))
    samples = np.frombuffer(smp, dtype=np.dtype([("cube", "u1", 24), ("pos", "u1", 3), ("pad", "u1")]))
    # Leaf ambient cubes are stored at a much lower scale than face lightmaps in many maps, so they get their own
    # exposure: the brightest 10% of samples land where the brightest 10% of lit surfaces do (linear 0.5).
    allc = decode_luxels(samples["cube"].tobytes())
    lum = allc.mean(axis=1)
    p90 = float(np.percentile(lum[lum > 0], 90)) if (lum > 0).any() else 1.0
    exposure = 0.5 / max(p90, 1e-6)
    seen, out = set(), []
    for li in range(min(len(leafs), len(index))):
        lf, ix = leafs[li], index[li]
        if lf["contents"] & 1:  # solid leaf
            continue
        lo, hi = lf["mins"].astype(float), lf["maxs"].astype(float)
        first, count = int(ix["first"]), int(ix["count"])
        for s in samples[first:first + count]:
            p = lo + (hi - lo) * s["pos"].astype(float) / 255.0
            r = rbx(p)
            key = (int(r[0] // PROBE_CELL), int(r[1] // PROBE_CELL), int(r[2] // PROBE_CELL))
            if key in seen:
                continue
            seen.add(key)
            # Source cube order: +x -x +y -y +z -z  ->  Roblox +X = Source -x, +Y = Source +z, +Z = Source +y
            cols = linear_to_srgb8(decode_luxels(s["cube"].tobytes()) * exposure)
            src = {"+x": cols[0], "-x": cols[1], "+y": cols[2], "-y": cols[3], "+z": cols[4], "-z": cols[5]}
            sides = [src["-x"], src["+x"], src["+z"], src["-z"], src["+y"], src["-y"]]
            out.append(struct.pack("<hhh", *(max(-32768, min(32767, int(round(v * 4)))) for v in r))
                       + bytes(int(c) for side in sides for c in side))
    return base64.b64encode(b"".join(out)).decode(), len(out)


def brush_volumes(bc, row):
    """A brush entity's brushes as (centre, size, planes): the brush's box in Roblox studs and its non-axial planes as
    "nx,ny,nz,d;..." (Roblox space, studs; inside = n . p <= d). Triggers use them for an exact hull test, so a
    slanted teleport slab under a ramp no longer teleports players who touch its bounding box."""
    import bspcollision
    m = row.get("model", "")
    if bc is None or not m.startswith("*"):
        return []
    mi = int(m[1:])
    if mi <= 0 or mi >= len(bc["models"]):
        return []
    o = vec(row.get("origin"))
    out = []
    for i in sorted(bspcollision.model_brushes(bc, mi)):
        br = bc["brushes"][i]
        lo, hi, planes = [-1e9] * 3, [1e9] * 3, []
        for sd in bc["sides"][int(br["first"]):int(br["first"]) + int(br["num"])]:
            n = bc["planes"]["n"][int(sd["plane"])].astype(float)
            d = float(bc["planes"]["d"][int(sd["plane"])]) + float(np.dot(n, o))
            axial = False
            for k in range(3):
                if n[k] == 1.0:
                    hi[k] = min(hi[k], d)
                    axial = True
                elif n[k] == -1.0:
                    lo[k] = max(lo[k], -d)
                    axial = True
            if not axial and not sd["bevel"]:
                rn = (-n[0], n[2], n[1])
                planes.append("%.5f,%.5f,%.5f,%.4f" % (rn[0], rn[1], rn[2], d / 16.0))
        if min(hi[k] - lo[k] for k in range(3)) <= 0 or max(abs(x) for x in lo + hi) > 1e8:
            continue
        centre = rbx([(lo[k] + hi[k]) / 2 for k in range(3)])
        size = [(hi[0] - lo[0]) / 16, (hi[2] - lo[2]) / 16, (hi[1] - lo[1]) / 16]
        out.append((centre, size, ";".join(planes)))
    return out


def build(bsp, name, rows, exposure, linear_to_srgb8, decode_luxels, lightmapped=True, bc=None):
    """XML of the map folder's children (everything but SourceVisual / SourceCollision / SourceEntities), plus the
    folder attributes and a summary."""
    w = Writer()
    by_name = {}
    for i, r in enumerate(rows):
        r["_index"] = i
        if r.get("targetname"):
            by_name.setdefault(r["targetname"], []).append(r)
    triggers, solids, ladders, spawns, weapons = [], [], [], [], []
    import bspcollision as _bc
    static_rows = {id(r) for r, _ in _bc.static_entities(rows)}  # their brushes are in SourceCollision

    def trigger_parts(base_name, r, box, query, attrs):
        """One part per brush (exact planes in SourcePlanes), else the model box."""
        vols = brush_volumes(bc, r)
        if not vols:
            triggers.append(part(w, base_name, [*box[0], 1, 0, 0, 0, 1, 0, 0, 0, 1], box[1], query=query, attrs=attrs))
            return
        for k, (c, s, planes) in enumerate(vols):
            a = dict(attrs)
            if planes:
                a["SourcePlanes"] = planes
            triggers.append(part(w, base_name if len(vols) == 1 else f"{base_name}_{k}",
                                 [*c, 1, 0, 0, 0, 1, 0, 0, 0, 1], s, query=query, attrs=a))
    doors, buttons, makers = [], [], []
    spawn_pts = {"T": [], "CT": [], "Other": []}
    unsupported = {}
    sun = None
    for r in rows:
        cls = r.get("classname", "")
        box = model_box(bsp, r)
        if cls in SPAWN_CLASSES:
            spawn_pts[SPAWN_CLASSES[cls]].append((rbx(vec(r.get("origin"))), vec(r.get("angles"))[1]))
        elif cls.startswith("weapon_"):
            weapons.append((cls, rbx(vec(r.get("origin"))), vec(r.get("angles"))[1]))
        elif cls == "light_environment":
            sun = r
        elif cls == "trigger_push" and box:
            flags = int(float(r.get("spawnflags") or 0))
            a = {"SourceTrigger": True, **io_attrs(r), "SourceSpeed": float(r.get("speed") or 0)}
            if flags & 1 == 0:
                trigger_parts(f"PushInert_{a['SourceEntityId']}", r, box, False, a)
                continue
            a.update({"PushSpeed": round(float(r.get("speed") or 0) / 16, 4), "PushDirection": rbx_dir(angles_dir(r.get("pushdir")))})
            if flags & 128:
                a["PushOnce"] = True
            trigger_parts(f"Push_{a['SourceEntityId']}", r, box, True, a)
        elif cls == "trigger_teleport" and box:
            a = {"SourceTrigger": True, **io_attrs(r)}
            dest = next(iter(by_name.get(r.get("target", ""), [])), None)
            if dest:
                a["TeleportTarget"] = rbx(vec(dest.get("origin")))
                ang = vec(dest.get("angles"))
                a["TeleportYaw"], a["TeleportPitch"] = ang[1], ang[0]
                if r.get("UseLandmarkAngles") == "1":
                    a["TeleportUseDestinationAngles"] = False
            trigger_parts(f"Teleport_{a['SourceEntityId']}", r, box, True, a)
        elif cls.startswith("trigger_") and box:
            a = {"SourceTrigger": True, **io_attrs(r)}
            trigger_parts(f"{cls}_{a['SourceEntityId']}", r, box, "SourceOutputs" in a, a)
        elif cls == "func_button" and box:
            a = io_attrs(r)
            buttons.append(r)
            triggers.append(part(w, f"Button_{a['SourceEntityId']}", [*box[0], 1, 0, 0, 0, 1, 0, 0, 0, 1], box[1],
                                 collide=True, query=True, attrs=a))
        elif cls == "func_ladder" and box:
            ladders.append(part(w, f"Ladder_{r['_index']}", [*box[0], 1, 0, 0, 0, 1, 0, 0, 0, 1], box[1], query=True,
                                attrs={"Ladder": True}))
        elif cls in SOLID_ENTITIES and box:
            a = io_attrs(r)
            if cls.startswith("func_breakable"):
                a.update({"Breakable": True, "SourceName": f"{cls}_{a['SourceEntityId']}", "RespawnTime": 30})
            if cls in ("func_door", "func_movelinear"):  # movelinear: Open / Close slide it movedistance along movedir
                doors.append(r)
            notsolid = cls == "func_brush" and r.get("Solidity") == "1"
            if id(r) in static_rows:
                # exact brushes in SourceCollision: this box only stays for weapons / +use / the entity's identity,
                # never for movement (Collision.BspWorld.PrepareMap puts it in the BSP world group)
                a["InBspCollision"] = True
            solids.append(part(w, f"{cls}_{a['SourceEntityId']}", [*box[0], 1, 0, 0, 0, 1, 0, 0, 0, 1], box[1],
                               collide=not notsolid, query=not notsolid, attrs=a))
        elif cls == "env_entity_maker":
            makers.append(r)
        elif cls == "point_template":
            # weapon stations: a template of a game_player_equip (or weapon) spawns that weapon here
            for k, v in r.items():
                if not (k.startswith("Template") and isinstance(v, str)):
                    continue
                for tgt in by_name.get(v, []):
                    tcls = tgt.get("classname", "")
                    wcls = tcls if tcls.startswith("weapon_") else next(
                        (wk for wk in tgt if wk.startswith("weapon_") and wk not in ("weapon_knife", "weapon_c4")), None)
                    if wcls:
                        weapons.append((wcls, rbx(vec(r.get("origin"))), vec(r.get("angles"))[1]))
                        break
        elif box and not cls.startswith(("func_illusionary", "func_detail", "func_areaportal", "func_occluder", "func_clip",
                                          "func_buyzone", "func_bomb_target", "func_precipitation", "func_dustmotes",
                                          "func_smokevolume", "func_lod", "func_nav_", "func_hostage_rescue")):
            unsupported[cls] = unsupported.get(cls, 0) + 1

    # ladders as world brushes (CS:GO / most Source maps: tools/toolsinvisibleladder, CONTENTS_LADDER, no func_ladder):
    # one Ladder part per brush, its exact box from the brush's axial planes
    if bc is not None:
        import bspcollision as _bcm
        for i in sorted(_bcm.model_brushes(bc, 0)):
            if not int(bc["brushes"]["contents"][i]) & 0x20000000:
                continue
            f, n = int(bc["brushes"]["first"][i]), int(bc["brushes"]["num"][i])
            lo_, hi_ = [None] * 3, [None] * 3
            for sd in bc["sides"][f:f + n]:
                nn = bc["planes"]["n"][int(sd["plane"])]
                dd = float(bc["planes"]["d"][int(sd["plane"])])
                for k in range(3):
                    if nn[k] == 1.0 and all(nn[j] == 0 for j in range(3) if j != k):
                        hi_[k] = dd
                    elif nn[k] == -1.0 and all(nn[j] == 0 for j in range(3) if j != k):
                        lo_[k] = -dd
            if None in lo_ or None in hi_:
                continue
            a, b = rbx(lo_), rbx(hi_)
            c = [round((a[k] + b[k]) / 2, 4) for k in range(3)]
            sz = [round(max(abs(b[k] - a[k]), 0.05), 4) for k in range(3)]
            ladders.append(part(w, f"Ladder_b{i}", [*c, 1, 0, 0, 0, 1, 0, 0, 0, 1], sz, query=True, attrs={"Ladder": True}))

    # spawns. Stray spawn points (a pair hidden under the map, e.g. surf_greatriver's two T spawns at z -3971) are not
    # used: clusters (spawns within 48 studs of each other) of at most 2 points are dropped when the map has 6 or more.
    def clusters(pts):
        groups, left = [], list(range(len(pts)))
        while left:
            g, stack = [], [left.pop()]
            while stack:
                a = stack.pop()
                g.append(a)
                near = [b for b in left if math.dist(pts[a], pts[b]) <= 48]
                for b in near:
                    left.remove(b)
                stack.extend(near)
            groups.append(g)
        return groups
    allp = [(k, i) for k in spawn_pts for i in range(len(spawn_pts[k]))]
    stray = set()
    if len(allp) >= 6:
        for g in clusters([spawn_pts[k][i][0] for k, i in allp]):
            if len(g) <= 2:
                stray.update(allp[j] for j in g)
    if stray:
        spawn_pts = {k: [p for i, p in enumerate(v) if (k, i) not in stray] for k, v in spawn_pts.items()}
    every = [p for k in spawn_pts for p, _ in spawn_pts[k]]
    for team, pts in spawn_pts.items():
        for i, (p, yaw) in enumerate(pts):
            y = math.radians(yaw)
            cs, sn = math.cos(y), math.sin(y)
            spawns.append(part(w, f"Spawn_{team}_{i + 1:02d}", [p[0], round(p[1] + 0.1, 3), p[2], -sn, 0, cs, 0, 1, 0, -cs, 0, -sn],
                               [4, 0.2, 4], attrs={"SpawnMarker": True, "Team": team}))
    side = [p for p, _ in spawn_pts["T"]] or every
    centre = [sum(v[i] for v in every) / len(every) for i in range(3)] if every else [0.0, 0.0, 0.0]
    # MapSpawn: a REAL spawn point (the one nearest the middle of the biggest cluster), never an average of spawns spread
    # over several areas (that put respawns in mid-air / inside corridors on surf_utopia_v3)
    home = centre
    if side:
        big = max(clusters(side), key=len)
        mid = [sum(side[j][i] for j in big) / len(big) for i in range(3)]
        home = list(min((side[j] for j in big), key=lambda p: math.dist(p, mid)))
    # checkpoint volumes (2026-12-04): 1 = the box around the spawns (the same group MapSpawn comes from: feet 0.5 below,
    # 6.1 above, 2 studs out to the sides), then the map's own trigger_momentum_timer_checkpoint brushes in
    # checkpoint_number order. Written as the Checkpoints ModuleScript below (data only; the BspEditor plugin reads and
    # edits the same format).
    checkpoints = []
    if side:
        grp = [side[j] for j in big]
        lo_ = [min(p[i] for p in grp) for i in range(3)]
        hi_ = [max(p[i] for p in grp) for i in range(3)]
        checkpoints.append(([lo_[0] - 2, lo_[1] - 0.5, lo_[2] - 2], [hi_[0] + 2, hi_[1] + 6.1, hi_[2] + 2], True))
    own = []
    for r in rows:
        if r.get("classname") == "trigger_momentum_timer_checkpoint":
            box = model_box(bsp, r)
            if box:
                c, sz = box
                try:
                    n = float(r.get("checkpoint_number") or 1e9)
                except ValueError:
                    n = 1e9
                own.append((n, [c[i] - sz[i] / 2 for i in range(3)], [c[i] + sz[i] / 2 for i in range(3)]))
    for _, lo_, hi_ in sorted(own, key=lambda e: e[0]):
        checkpoints.append((lo_, hi_, False))
    spawns.append(part(w, "MapSpawn", look_cf([home[0], round(home[1] + 0.1, 3), home[2]], [centre[0] + 0.01, home[1] + 0.1, centre[2] + 1]),
                       [4, 0.2, 4]))
    mins = [float(x) for x in bsp.models[0]["mins"]]
    maxs = [float(x) for x in bsp.models[0]["maxs"]]
    lo, hi = rbx(mins), rbx(maxs)
    lo, hi = [min(lo[i], hi[i]) for i in range(3)], [max(lo[i], hi[i]) for i in range(3)]
    spawns.append(part(w, "VoidTrigger", [round((lo[0] + hi[0]) / 2, 2), round(lo[1] - 40, 2), round((lo[2] + hi[2]) / 2, 2), 1, 0, 0, 0, 1, 0, 0, 0, 1],
                       [round(hi[0] - lo[0] + 400, 1), 8, round(hi[2] - lo[2] + 400, 1)], attrs={"VoidTrigger": True}))
    flat = [home[0] - centre[0], 0.0, home[2] - centre[2]]
    d = math.hypot(flat[0], flat[2])
    back = [flat[0] / d, 0.0, flat[2] / d] if d > 1 else [0.0, 0.0, 1.0]
    thumb = part(w, "ThumbnailCamera", look_cf([home[0] + back[0] * 20, home[1] + 18, home[2] + back[2] * 20], centre), [1, 1, 1],
                 attrs={"FieldOfView": 70})
    weapon_parts = []
    for i, (cls, p, yaw) in enumerate(weapons):
        a = math.radians(yaw - 90)
        weapon_parts.append(part(w, f"Weapon_{i + 1:02d}", [p[0], p[1], p[2], math.cos(a), 0, math.sin(a), 0, 1, 0, -math.sin(a), 0, math.cos(a)],
                                 [1, 0.2, 1], attrs={"SourceWeapon": cls}))

    # EntityData (same format as tools/source_map_extractor/bsp_entities.py)
    def v3(t):
        return "Vector3.new(%.4f, %.4f, %.4f)" % tuple(t)

    def lua(s):
        return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'

    lines = ["-- EntityData: generated by tools/bsp_converter from the map's .bsp. Read by Gameplay.SourceTriggers.", "return {", "Doors = {"]
    for r in doors:
        box = model_box(bsp, r)
        md = bsp.models[int(r["model"][1:])]
        size = [float(md["maxs"][i] - md["mins"][i]) for i in range(3)]
        dvec = angles_dir(r.get("movedir"))
        travel = abs(dvec[0] * size[0]) + abs(dvec[1] * size[1]) + abs(dvec[2] * size[2]) - float(r.get("lip") or 0)
        if r.get("classname") == "func_movelinear":
            travel = float(r.get("movedistance") or 100)
        lines.append('\t["%s"] = { Name = %s, Direction = %s, Travel = %.3f, Speed = %.3f, Wait = %s, StartOpen = %s },' % (
            r.get("hammerid") or f"e{r['_index']}", lua(r.get("targetname", "")), v3(rbx_dir(dvec)), max(travel, 0) / 16.0,
            float(r.get("speed") or 100) / 16.0, float(r.get("wait") or 4), "true" if int(float(r.get("spawnflags") or 0)) & 1 else "false"))
    lines += ["},", "Buttons = {"]
    for r in buttons:
        box = model_box(bsp, r)
        lines.append('\t["%s"] = { Name = %s, Centre = %s, Size = %s, Flags = %d, Wait = %s, Outputs = %s },' % (
            r.get("hammerid") or f"e{r['_index']}", lua(r.get("targetname", "")), v3(box[0]), v3(box[1]),
            int(float(r.get("spawnflags") or 0)), float(r.get("wait") or 1), lua(outputs_attr(r))))
    lines += ["},", "Makers = {"]
    for r in makers:
        weapon = None
        for t in by_name.get(r.get("EntityTemplate", ""), []):
            for k, v in t.items():
                if k.startswith("Template") and isinstance(v, str):
                    for x in by_name.get(v, []):
                        if x.get("classname", "").startswith("weapon_"):
                            weapon = x["classname"]
        if weapon and r.get("targetname"):
            lines.append("\t[%s] = { Weapon = %s, Position = %s }," % (lua(r["targetname"]), lua(weapon), v3(rbx(vec(r.get("origin"))))))
    # Logic: point entities that only route I/O (logic_relay, logic_case, logic_timer, logic_auto) and Destinations
    # (every named point entity's position as feet, for AddOutput "target <name>" on a trigger_teleport at run time).
    lines += ["},", "Logic = {"]
    for r in rows:
        cls = r.get("classname", "")
        if cls in ("logic_relay", "logic_case", "logic_timer", "logic_auto", "logic_branch") and (r.get("targetname") or cls == "logic_auto"):
            extra = ""
            if cls == "logic_timer":
                extra = ", RefireTime = %s, StartDisabled = %s" % (float(r.get("RefireTime") or 1),
                                                                    "true" if r.get("StartDisabled") == "1" else "false")
            elif cls == "logic_relay":
                extra = ", StartDisabled = %s" % ("true" if r.get("StartDisabled") == "1" else "false")
            lines.append("\t[%s] = { Class = %s, Outputs = %s%s }," % (
                lua(r.get("targetname") or f"auto_{r['_index']}"), lua(cls), lua(outputs_attr(r)), extra))
    lines += ["},", "Destinations = {"]
    seen_dest = set()
    for r in rows:
        n = r.get("targetname")
        if n and n not in seen_dest and r.get("origin") and r.get("classname", "").startswith(("info_teleport_destination", "info_target", "info_landmark", "info_player_", "point_teleport")):
            seen_dest.add(n)
            o = vec(r.get("origin"))
            ang = vec(r.get("angles"))
            lines.append("\t[%s] = { Feet = %s, Yaw = %.2f, Pitch = %.2f }," % (lua(n), v3(rbx(o)), ang[1], ang[0]))
    lines += ["},", "}"]
    entity_data = w.item("ModuleScript", "EntityData", f'<ProtectedString name="Source"><![CDATA[{chr(10).join(lines)}\n]]></ProtectedString>')

    # light probes
    probes, nprobes = light_probes(bsp, exposure, linear_to_srgb8, decode_luxels)
    probe_mod = w.item("ModuleScript", "SourceLightProbes", '<ProtectedString name="Source"><![CDATA['
                       "-- BSP ambient light samples (tools/bsp_converter): base64 of int16 x3 (studs x 4) + 6 x RGB8 per sample\n"
                       f'return "{probes}"\n]]></ProtectedString>')

    # lighting: the meshes carry the BSP lighting, so Roblox adds none of its own (no double lighting)
    settings = ("-- The BSP lightmaps are baked into the meshes: Roblox lighting stays flat (no sun, no shadows, white ambient).\n"
                "return {\n\tAmbient = Color3.fromRGB(255, 255, 255),\n\tOutdoorAmbient = Color3.fromRGB(255, 255, 255),\n"
                "\tBrightness = 0,\n\tExposureCompensation = 0,\n\tGlobalShadows = false,\n\tEnvironmentDiffuseScale = 0,\n"
                "\tEnvironmentSpecularScale = 0,\n\tColorShift_Top = Color3.new(0, 0, 0),\n\tColorShift_Bottom = Color3.new(0, 0, 0),\n"
                "\tClockTime = 14,\n}\n")
    lighting = w.folder("Lighting", [w.item("ModuleScript", "Lighting", f'<ProtectedString name="Source"><![CDATA[{settings}]]></ProtectedString>')])

    prefix = name.split("_")[0].lower()
    mode = {"surf": "surf", "bhop": "bhop", "kz": "bhop", "climb": "bhop"}.get(prefix, "")

    def val(cls, key, v):
        tag = {"StringValue": "string", "NumberValue": "double"}[cls]
        return w.item(cls, key, f'<{tag} name="Value">{escape(str(v))}</{tag}>')

    info = w.item("Configuration", "Info", "", "".join([
        val("StringValue", "MapName", name), val("StringValue", "Author", ""), val("StringValue", "GameMode", mode),
        val("StringValue", "Scale", "16 Source units = 1 stud"), val("StringValue", "Converter", "tools/bsp_converter"),
        val("NumberValue", "SpawnsT", len(spawn_pts["T"])), val("NumberValue", "SpawnsCT", len(spawn_pts["CT"]))]))
    def num(v):
        v = round(float(v), 2)
        return str(int(v)) if v == int(v) else str(v)

    cp_lines = []
    for i, (lo_, hi_, from_spawns) in enumerate(checkpoints, 1):
        mins = [-hi_[0] * 16, lo_[2] * 16, lo_[1] * 16]
        maxs = [-lo_[0] * 16, hi_[2] * 16, hi_[1] * 16]
        cp_lines.append("\t{ Number = %d, Min = Vector3.new(%s), Max = Vector3.new(%s), SourceMins = { %s }, SourceMaxs = { %s }%s }," % (
            i, ", ".join(num(v) for v in lo_), ", ".join(num(v) for v in hi_), ", ".join(num(v) for v in mins),
            ", ".join(num(v) for v in maxs), ", FromSpawns = true" if from_spawns else ""))
    cp_mod = w.item("ModuleScript", "Checkpoints", '<ProtectedString name="Source"><![CDATA['
                    "-- Checkpoint volumes (BspEditor / bsp_converter): axis-aligned boxes, Min / Max in studs, numbered 1..n;\n"
                    "-- 1 = the box around the spawns. Map data only: nothing in the game reads it yet.\nreturn {\n"
                    + "\n".join(cp_lines) + "\n}\n]]></ProtectedString>")
    xml = "".join([info, thumb, entity_data, probe_mod, lighting, cp_mod,
                   w.folder("Collision", [w.folder("Solid", solids), w.folder("Ladders", ladders)]),
                   w.folder("Triggers", triggers), w.folder("SpawnMarkers", spawns), w.folder("WeaponSpawns", weapon_parts)])
    folder_attrs = {"LightmapBaked": True, "BspPackage": True}
    if mode:
        folder_attrs["GameMode"] = mode
    summary = {"checkpoints": len(checkpoints), "triggers": len(triggers), "entity_solids": len(solids), "ladders": len(ladders),
               "spawns": {k: len(v) for k, v in spawn_pts.items()}, "weapons": len(weapon_parts), "doors": len(doors),
               "buttons": len(buttons), "makers": len(makers), "light_probes": nprobes, "game_mode": mode,
               "unsupported_brush_entities": unsupported}
    return xml, folder_attrs, summary
