"""Static world collision straight from the BSP, for the Roblox Source engine's brush trace (Source.Collision.BspWorld).

The BSP is the authority: every world brush (model 0: worldspawn + func_detail + clips) whose contents block players
(MASK_PLAYERSOLID) is exported with ALL its sides, bevel planes included, exactly as compiled (float32, no rounding),
converted to Roblox space: (x, y, z) Source -> (-x, z, y) Roblox, distances / 16 (both exact in float32).
STATIC brush entities are exported too (2026-12-01): func_wall, func_brush that is always solid, and func_door /
func_movelinear / func_wall_toggle / func_brush that nothing can ever move or switch (no output anywhere targets them, no
parent): their brushes are moved by the entity origin (d' = d + n . origin) and appended after the world brushes, so a
bhop platform top (bhop_cobblestone's func_door) collides exactly like the world. Their Roblox parts are then tagged
InBspCollision (mapfolder.py) and leave the movement queries. Rotated entities and everything that can move, break or be
toggled (doors that are targeted, func_breakable, buttons, func_physbox, triggers ...) stay Roblox parts.

Format (version 1), little-endian, then zlib, then base64:
    "SBSP"  u16 version  u32 planes  u32 brushes  u32 sides
    planes  : float32 nx[], ny[], nz[], d[]  stored byte-shuffled (byte 0 of every float, then byte 1, ...)
    brushes : u32 contents[], u16 sideCount[]          (a brush's sides follow the previous brush's)
    sides   : u16 plane[], u8 flags[]                  (flags bit 0 = bevel)
    tree (v2): u32 worldBrushes, nodes, leafs, leafBrushes; u32 nodePlane[]; i32 child0[], child1[] (>= 0 node,
               < 0: leaf -1-c); u32 leafFirst[]; u16 leafCount[]; u32 leafBrush[] (exported brush + 1, 0 = not exported)
               Model 0's BSP tree, for Source's brush visiting order (CM_RecursiveHullCheck). Node planes that no side
               uses come after all side planes. Brushes after worldBrushes (entity brushes, prop hulls) are traced
               after the world, each like a separate entity (replaces the result only when strictly nearer).
A brush's AABB is its six axial planes (the compiler adds them to every brush; checked on export).

Usage (an already extracted map):  python -m mapconv.bspcollision <map.bsp> <out folder>
    writes <out>/extra/collision/bsp_collision.json (report) and <out>/<map>_bspcollision.rbxmx (the module to insert
    into the map folder).
Independent implementation of the documented BSP format (no Valve code).
"""
import base64
import json
import os
import struct
import sys
import zlib

import numpy as np

CONTENTS_SOLID = 0x1
CONTENTS_WINDOW = 0x2
CONTENTS_GRATE = 0x8
CONTENTS_MOVEABLE = 0x4000
CONTENTS_PLAYERCLIP = 0x10000
CONTENTS_MONSTER = 0x2000000
MASK_PLAYERSOLID = CONTENTS_SOLID | CONTENTS_PLAYERCLIP | CONTENTS_WINDOW | CONTENTS_MONSTER | CONTENTS_GRATE | CONTENTS_MOVEABLE

FORMAT_VERSION = 2


def _lumps(data):
    ident, version = struct.unpack_from("<4si", data, 0)
    if ident != b"VBSP":
        raise ValueError("not a Source BSP")
    return version, [struct.unpack_from("<iiii", data, 8 + i * 16) for i in range(64)]


def _lump(data, lumps, i):
    ofs, ln, _, _ = lumps[i]
    return data[ofs:ofs + ln]


def read(bsp_path):
    """-> dict with planes (n, d), brushes, sides, models, nodes, leafs, leafbrushes (numpy arrays)."""
    data = open(bsp_path, "rb").read()
    version, lumps = _lumps(data)
    planes = np.frombuffer(_lump(data, lumps, 1), dtype=np.dtype([("n", "<f4", 3), ("d", "<f4"), ("t", "<i4")]))
    brushes = np.frombuffer(_lump(data, lumps, 18), dtype=np.dtype([("first", "<i4"), ("num", "<i4"), ("contents", "<i4")]))
    sides = np.frombuffer(_lump(data, lumps, 19), dtype=np.dtype([("plane", "<u2"), ("texinfo", "<i2"), ("disp", "<i2"), ("bevel", "<u1"), ("thin", "<u1")]))
    models = np.frombuffer(_lump(data, lumps, 14), dtype=np.dtype([("mins", "<f4", 3), ("maxs", "<f4", 3), ("origin", "<f4", 3), ("head", "<i4"), ("ff", "<i4"), ("nf", "<i4")]))
    nodes = np.frombuffer(_lump(data, lumps, 5), dtype=np.dtype([("plane", "<i4"), ("children", "<i4", 2), ("mins", "<i2", 3), ("maxs", "<i2", 3), ("ff", "<u2"), ("nf", "<u2"), ("area", "<i2"), ("pad", "<i2")]))
    leafs = np.frombuffer(_lump(data, lumps, 10), dtype=np.dtype([("contents", "<i4"), ("cluster", "<i2"), ("areaflags", "<i2"), ("mins", "<i2", 3), ("maxs", "<i2", 3), ("flf", "<u2"), ("nlf", "<u2"), ("flb", "<u2"), ("nlb", "<u2"), ("water", "<i2"), ("pad", "<i2")]))
    leafbrushes = np.frombuffer(_lump(data, lumps, 17), dtype="<u2")
    ndisp = lumps[26][1] // 176
    return {"version": version, "planes": planes, "brushes": brushes, "sides": sides, "models": models, "nodes": nodes,
            "leafs": leafs, "leafbrushes": leafbrushes, "displacements": ndisp}


def model_brushes(b, m):
    out = set()
    stack = [int(b["models"]["head"][m])]
    while stack:
        n = stack.pop()
        if n < 0:
            leaf = b["leafs"][-1 - n]
            f, c = int(leaf["flb"]), int(leaf["nlb"])
            out.update(int(x) for x in b["leafbrushes"][f:f + c])
        else:
            stack.extend(int(c) for c in b["nodes"]["children"][n])
    return out


STATIC_ALWAYS = {"func_wall"}
STATIC_IF_UNTARGETED = {"func_door", "func_movelinear", "func_wall_toggle", "func_brush"}


def _vec(s):
    try:
        v = [float(x) for x in (s or "0 0 0").split()]
        return (v + [0.0, 0.0, 0.0])[:3]
    except ValueError:
        return [0.0, 0.0, 0.0]


def static_entities(entities):
    """[(entity, model index)] of the brush entities whose collision never changes (see the module docstring)."""
    targeted = set()
    for e in entities:
        for _, v in (e.get("_outputs") or e.get("outputs") or []):
            t = v.replace("\x1b", ",").split(",")[0].strip().lower()
            if t:
                targeted.add(t)
    out = []
    for e in entities:
        cls = e.get("classname", "")
        m = e.get("model", "")
        if not m.startswith("*") or m == "*0":
            continue
        if cls not in STATIC_ALWAYS and cls not in STATIC_IF_UNTARGETED:
            continue
        if e.get("parentname"):
            continue
        if any(abs(a) > 1e-6 for a in _vec(e.get("angles"))):
            continue  # rotated models: their axial planes would not stay axial (format v1 bounds); left as parts
        name = (e.get("targetname") or "").lower()
        if cls in STATIC_IF_UNTARGETED and name and name in targeted:
            continue
        if cls == "func_brush":
            solidity = (e.get("Solidity") or e.get("solidity") or "0").strip()
            if solidity == "1" or e.get("StartDisabled") == "1":
                continue  # never solid / starts off
        if cls == "func_wall_toggle" and int(float(e.get("spawnflags") or 0)) & 1:
            continue  # starts invisible (non-solid)
        out.append((e, int(m[1:])))
    return out


def collision_brushes(b, entities=None):
    """The exported brushes in order: [(brush index, origin (Source), owner entity or None)], world first, then
    static brush entities (each model's brushes, sorted)."""
    out = [(i, None, None) for i in sorted(model_brushes(b, 0)) if int(b["brushes"]["contents"][i]) & MASK_PLAYERSOLID]
    for e, mi in static_entities(entities or []):
        if mi >= len(b["models"]):
            continue
        o = np.array(_vec(e.get("origin")), dtype=np.float64)
        for i in sorted(model_brushes(b, mi)):
            if int(b["brushes"]["contents"][i]) & MASK_PLAYERSOLID:
                out.append((i, o, e))
    return out


def build(bsp_path, extra_hulls=None, entities=None):
    """-> (encoded string, report dict). extra_hulls: convex solids from packed prop models (props.py), each a list of
    Source (normal, dist) planes; appended after the world brushes as CONTENTS_SOLID brushes."""
    b = read(bsp_path)
    order = collision_brushes(b, entities)
    world = [i for i, o, _ in order]
    remap, plane_ids, side_planes, side_flags, contents, counts = {}, [], [], [], [], []
    moved = {}  # (plane, origin key) -> index into extra planes (planes of an entity moved by its origin)
    extra_planes = []  # Source (n, d) for planes that are not in the BSP's plane lump
    missing_axial = 0
    n_entity = 0
    for i, origin, owner in order:
        br = b["brushes"][i]
        ss = b["sides"][int(br["first"]):int(br["first"]) + int(br["num"])]
        axial = set()
        shift = origin is not None and bool(np.any(origin != 0))
        n_entity += owner is not None
        for s in ss:
            p = int(s["plane"])
            n = b["planes"]["n"][p]
            for k in range(3):
                if n[k] in (1.0, -1.0):
                    axial.add((k, float(n[k])))
            if shift:
                key = (p, tuple(origin))
                if key not in moved:
                    nn = b["planes"]["n"][p].astype(np.float64)
                    extra_planes.append((nn, float(b["planes"]["d"][p]) + float(np.dot(nn, origin))))
                    moved[key] = len(extra_planes)
                side_planes.append(-moved[key])
            else:
                if p not in remap:
                    remap[p] = len(plane_ids)
                    plane_ids.append(p)
                side_planes.append(remap[p])
            side_flags.append(1 if s["bevel"] else 0)
        if len(axial) != 6:
            missing_axial += 1
        contents.append(int(br["contents"]))
        counts.append(len(ss))
    n_extra = 0
    for planes in extra_hulls or []:
        pts_planes = list(planes)
        sides = []
        for k in range(3):  # axial bounds (format v1 reads a brush's AABB from them) unless already a face
            for sgn in (1.0, -1.0):
                n = np.zeros(3)
                n[k] = sgn
                sides.append((n, None, 1))  # always exact: BspWorld reads bounds from exactly axial planes
        sides = [(m, dd, 0) for m, dd in pts_planes if max(abs(m)) < 0.9999] + sides
        # axial plane distances: support of the hull = max over its vertices, found from the plane set via the
        # caller-provided bounds (stored on the list object)
        lo, hi = planes.bounds
        for m, dd, bev in sides:
            if dd is None:
                k = int(np.argmax(np.abs(m)))
                dd = hi[k] if m[k] > 0 else -lo[k]
            extra_planes.append((m, dd))
            side_planes.append(-len(extra_planes))  # resolved below
            side_flags.append(bev)
        contents.append(CONTENTS_SOLID)
        counts.append(len(sides))
        n_extra += 1
    if extra_planes:
        base = len(plane_ids)
        side_planes = [base + (-p - 1) if p < 0 else p for p in side_planes]
    if len(plane_ids) + len(extra_planes) >= 65536:
        raise ValueError("more than 65535 distinct planes: sides cannot index them")
    # Format v2: model 0's BSP tree (nodes, leafs, leaf brush lists), so the runtime visits brushes in Source's order
    # (CM_RecursiveHullCheck / CM_TraceToLeaf). The order decides which of two brushes a trace reports when both are hit
    # at the same fraction (a fraction-0 tie at a seam between coplanar ramp brushes): Source keeps the first one found.
    n_world_brushes = sum(1 for _, _, o in order if o is None)  # world brushes come first in `order`
    world_index = {world[k]: k for k in range(n_world_brushes)}
    node_ids, leaf_ids = {}, {}
    node_list, leaf_list = [], []
    stack = [int(b["models"]["head"][0])]
    while stack:  # number the subtree breadth-first; children reference indices, so order of numbering is free
        nd_ = stack.pop()
        if nd_ < 0:
            if nd_ not in leaf_ids:
                leaf_ids[nd_] = len(leaf_list)
                leaf_list.append(-1 - nd_)
            continue
        if nd_ in node_ids:
            continue
        node_ids[nd_] = len(node_list)
        node_list.append(nd_)
        stack.extend(int(c) for c in b["nodes"]["children"][nd_])
    tail_planes = []  # node planes that no exported side uses: appended after every side plane (u32 indices)
    tail_index = {}
    base_total = len(plane_ids) + len(extra_planes)

    def node_plane(pi):
        if pi in remap:
            return remap[pi]
        if pi not in tail_index:
            tail_index[pi] = base_total + len(tail_planes)
            tail_planes.append(pi)
        return tail_index[pi]

    tree_nodes = []
    for nd_ in node_list:
        c0, c1 = (int(c) for c in b["nodes"]["children"][nd_])
        enc = lambda c: node_ids[c] if c >= 0 else -1 - leaf_ids[c]  # noqa: E731
        tree_nodes.append((node_plane(int(b["nodes"]["plane"][nd_])), enc(c0), enc(c1)))
    leaf_first, leaf_count, leaf_brushes = [], [], []
    for li in leaf_list:
        leaf = b["leafs"][li]
        f0, c = int(leaf["flb"]), int(leaf["nlb"])
        leaf_first.append(len(leaf_brushes))
        lst = [world_index.get(int(x), -1) + 1 for x in b["leafbrushes"][f0:f0 + c]]
        leaf_brushes.extend(lst)
        leaf_count.append(len(lst))
    n = b["planes"]["n"][plane_ids].astype("<f4")
    d = b["planes"]["d"][plane_ids].astype("<f4")
    if extra_planes:
        n = np.concatenate([n, np.array([m for m, _ in extra_planes], "<f4")])
        d = np.concatenate([d, np.array([dd for _, dd in extra_planes], "<f4")])
    if tail_planes:
        n = np.concatenate([n, b["planes"]["n"][tail_planes].astype("<f4")])
        d = np.concatenate([d, b["planes"]["d"][tail_planes].astype("<f4")])
    # Source (x, y, z) -> Roblox (-x, z, y); distances in studs. Negation, permutation and / 16 are exact in float32.
    rn = np.stack([-n[:, 0], n[:, 2], n[:, 1]], axis=1).astype("<f4")
    rd = (d / np.float32(16)).astype("<f4")
    floats = np.concatenate([rn[:, 0], rn[:, 1], rn[:, 2], rd]).astype("<f4")
    shuffled = floats.view("u1").reshape(-1, 4).T.copy().tobytes()
    header = b"SBSP" + struct.pack("<HIII", FORMAT_VERSION, len(n), len(world) + n_extra, len(side_planes))
    n_world = sum(1 for _, _, o in order if o is None)
    tn = np.array(tree_nodes, dtype=np.int64).reshape(-1, 3)
    tree = (struct.pack("<IIII", n_world, len(tree_nodes), len(leaf_list), len(leaf_brushes))
            + tn[:, 0].astype("<u4").tobytes() + tn[:, 1].astype("<i4").tobytes() + tn[:, 2].astype("<i4").tobytes()
            + np.array(leaf_first, "<u4").tobytes() + np.array(leaf_count, "<u2").tobytes()
            + np.array(leaf_brushes, "<u4").tobytes())
    raw = (header + shuffled
           + np.array(contents, "<u4").tobytes() + np.array(counts, "<u2").tobytes()
           + np.array(side_planes, "<u2").tobytes() + np.array(side_flags, "u1").tobytes() + tree)
    encoded = base64.b64encode(zlib.compress(raw, 9)).decode("ascii")
    report = {"format": FORMAT_VERSION, "brushes": len(world) + n_extra, "prop_hulls": n_extra, "entity_brushes": n_entity,
              "static_entities": len({id(o) for _, _, o in order if o is not None}), "sides": len(side_planes),
              "bevel_sides": int(sum(side_flags)), "planes": len(n), "raw_bytes": len(raw),
              "encoded_chars": len(encoded), "brushes_without_6_axial_planes": missing_axial,
              "displacements_not_exported": b["displacements"], "tree_nodes": len(tree_nodes), "tree_leafs": len(leaf_list),
              "leaf_brushes": len(leaf_brushes)}
    if missing_axial:
        raise ValueError(f"{missing_axial} brushes lack an axial plane: their bounds cannot be read (format v1)")
    return encoded, report


MODULE_HEADER = """-- SourceCollision: this map's static world collision, exported from the BSP by the map extractor
-- (mapconv/bspcollision.py). Read by Source.Collision.BspWorld. Do not edit: re-export instead.
"""


# Roblox refuses a script Source of 200,000 characters or more when it is set from code, so large maps split the base64
# text across child ModuleScripts (Data1, Data2, ...) that the parent concatenates. Collision.BspWorld only reads the
# parent's Data field either way.
DATA_CHUNK = 150000


def _chunks(encoded):
    return [encoded[i:i + DATA_CHUNK] for i in range(0, len(encoded), DATA_CHUNK)]


def module_source(encoded, report):
    stats = json.dumps(report, sort_keys=True)
    info = (f' Format = {FORMAT_VERSION}, Brushes = {report["brushes"]}, Sides = {report["sides"]}, '
            f'Planes = {report["planes"]}, PropHulls = {report.get("prop_hulls", 0)}, '
            f'EntityBrushes = {report.get("entity_brushes", 0)}, ')
    if len(encoded) <= DATA_CHUNK:
        return MODULE_HEADER + f"-- {stats}\n" + f'return {{{info}Data = "{encoded}" }}\n'
    parts = " .. ".join(f"require(script.Data{i + 1})" for i in range(len(_chunks(encoded))))
    return (MODULE_HEADER + f"-- {stats}\n"
            + "-- The data is split across child modules (a script Source is capped at 200,000 characters).\n"
            + f"return {{{info}Data = {parts} }}\n")


def _chunk_source(i, chunk):
    return f'-- part {i} of the base64 collision data (concatenated by the parent)\nreturn "{chunk}"\n'


def module_item_xml(encoded, report):
    """A ModuleScript <Item> named SourceCollision (with Data1..N children for large maps), for an .rbxmx / .rbxlx."""
    src = module_source(encoded, report)
    children = ""
    if len(encoded) > DATA_CHUNK:
        for i, chunk in enumerate(_chunks(encoded), 1):
            children += (f'<Item class="ModuleScript" referent="RBXSourceCollisionData{i}"><Properties>'
                         f'<string name="Name">Data{i}</string>'
                         f'<ProtectedString name="Source"><![CDATA[{_chunk_source(i, chunk)}]]></ProtectedString>'
                         '</Properties></Item>')
    return ('<Item class="ModuleScript" referent="RBXSourceCollision"><Properties>'
            '<string name="Name">SourceCollision</string>'
            f'<ProtectedString name="Source"><![CDATA[{src}]]></ProtectedString>'
            f'</Properties>{children}</Item>')


def standalone_rbxmx(encoded, report):
    return ('<roblox xmlns:xmime="http://www.w3.org/2005/05/xmlmime" version="4">'
            + module_item_xml(encoded, report) + "</roblox>")


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 1
    bsp_path, out = argv
    name = os.path.splitext(os.path.basename(bsp_path))[0]
    encoded, report = build(bsp_path)
    coll_dir = os.path.join(out, "extra", "collision")
    os.makedirs(coll_dir, exist_ok=True)
    json.dump(report, open(os.path.join(coll_dir, "bsp_collision.json"), "w"), indent=1)
    path = os.path.join(out, f"{name}_bspcollision.rbxmx")
    open(path, "w", encoding="utf8").write(standalone_rbxmx(encoded, report))
    print(f"{name}: {report['brushes']} brushes, {report['sides']} sides ({report['bevel_sides']} bevels), "
          f"{report['planes']} planes -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
