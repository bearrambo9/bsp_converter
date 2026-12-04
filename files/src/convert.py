"""bsp_converter: Source BSP -> Roblox map package (visual batches + baked lighting + BSP collision + entities).

    python convert.py <map.bsp> [out_dir] [--cell 1024] [--exposure 1.0]

Output: <out_dir>/<map>/<map>_package.rbxmx, a Folder named after the map with
    SourceVisual     ModuleScript (+ Data1..N): compiled render faces batched by region and render class, and the
                     baked lighting atlas pages (lightmap x flat material colour). Built into MeshParts on the
                     client at load time by ReplicatedStorage.Source.BspConverter (EditableMesh / EditableImage).
    SourceCollision  ModuleScript (+ Data1..N): the brush collision world (same format Collision.BspWorld reads).
    SourceEntities   ModuleScript: every entity with its keys and I/O outputs (JSON), brush-entity bounds.
and <map>_report.json (counts, materials, unsupported entities, timings).

Offline (here): everything that needs the whole BSP or heavy maths - polygon extraction, lightmap decoding and
packing, batching, collision brushes. Runtime (Luau): decoding the package and creating meshes / images.
"""
import base64
import re
import json
import math
import os
import struct
import sys
import time
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)  # tools/bsp_converter/files (the code lives in files/src/)
REPO = os.path.dirname(ROOT)  # tools/bsp_converter
sys.path.insert(0, HERE)

from bspfile import BspFile, SURF_NOLIGHT  # noqa: E402
from materials import Materials  # noqa: E402
import bspcollision  # noqa: E402
import mapfolder  # noqa: E402
import texlib  # noqa: E402
import props as _props  # noqa: E402
import glb  # noqa: E402

FORMAT = "SBSPV1"  # flat colour x lightmap atlas pages
FORMAT_V2 = "SBSPV2"  # replacement textures + vertex-colour lighting
# the CC0 texture library: texture_library/ next to this file (shipped with the converter), else the game repo's
# assets/materials (older layout)
LIBRARY_ROOT = os.path.join(ROOT, "texture_library")
if not os.path.isfile(os.path.join(LIBRARY_ROOT, "library.json")):
    LIBRARY_ROOT = os.path.normpath(os.path.join(REPO, "..", "..", "assets", "materials"))
PAGE = 1024  # lighting atlas page size (EditableImage limit is 1024 x 1024)
MAX_TRIS = 20000  # triangles per batch
AUTO_TARGET = 0.5  # linear brightness of the 90th-percentile lit surface after auto exposure
CHUNK = 150000  # characters per data ModuleScript (Studio caps a script Source at 200,000)

# brush entities whose faces are drawn (others are tools / triggers / logic)
VISIBLE_BRUSH_ENTITIES = {
    "func_brush", "func_door", "func_door_rotating", "func_button", "func_rot_button", "func_breakable",
    "func_breakable_surf", "func_illusionary", "func_movelinear", "func_rotating", "func_wall", "func_wall_toggle",
    "func_physbox", "func_physbox_multiplayer", "func_tracktrain", "func_train", "func_water_analog", "func_lod",
    "func_reflective_glass", "func_conveyor", "func_detail_blocker", "momentary_rot_button", "func_tanktrain",
}



JAIL_NAME = re.compile(r"jail|jdoor|prison|kalej", re.I)
JAIL_DOORS = {"func_door", "func_door_rotating", "func_brush", "func_wall_toggle", "func_breakable", "func_wall"}
# stock see-through materials (grates, fences) a map uses without packing their VMT: classed opaque by name alone,
# but around a jail they are its walls (surf_ski_2_go: de_nuke/nuke_metalgrate_01)
SEE_THROUGH = re.compile(r"grate|chainlink|fence|wire|mesh", re.I)
JAIL_MARGIN = 128.0  # Source units around a jail barrier whose glass counts as the jail's


def jail_barriers(bsp, ents):
    """Jail barriers from the entity data: a door-like brush entity that a func_button opens, where the door or the
    button is jail-named (activateJailbreak -> Jailbreak, jbutton -> jdoor, "jailo durys"). Returns
    ({entity _index}, [(mins, maxs)] in Source units) - the barriers, and the boxes whose nearby glass is jail glass."""
    opened = {}  # targetname -> names of the buttons that fire it
    for e in ents:
        if e.get("classname", "") in ("func_button", "func_rot_button", "momentary_rot_button"):
            for _, v in e.get("_outputs", []):
                tgt = v.replace("\x1b", ",").split(",")[0].strip().lower()
                if tgt:
                    opened.setdefault(tgt, []).append(e.get("targetname", ""))
    idx, boxes = set(), []
    for e in ents:
        name = e.get("targetname", "")
        model = e.get("model", "")
        if e.get("classname", "") not in JAIL_DOORS or not name or not model.startswith("*"):
            continue
        buttons = opened.get(name.lower())
        if buttons is None or not (JAIL_NAME.search(name) or any(JAIL_NAME.search(b or "") for b in buttons)):
            continue
        mi = int(model[1:])
        if mi >= len(bsp.models):
            continue
        o = np.array([float(x) for x in e.get("origin", "0 0 0").split()[:3]] + [0, 0, 0])[:3]
        m = bsp.models[mi]
        idx.add(e.get("_index"))
        boxes.append((m["mins"] + o - JAIL_MARGIN, m["maxs"] + o + JAIL_MARGIN))
    return idx, boxes


def entity_id(ent):
    """The id SourceTriggers uses for an entity: its hammerid, else e<index in the entity lump> (mapfolder.py too)."""
    return str(ent.get("hammerid") or f"e{ent.get('_index', 0)}")


def to_roblox(p):
    """Source units (x, y, z) -> Roblox studs (-x, z, y) / 16."""
    p = np.asarray(p, dtype=np.float64)
    return np.stack([-p[..., 0], p[..., 2], p[..., 1]], axis=-1) / 16.0


def decode_luxels(raw):
    """ColorRGBExp32 -> linear RGB floats."""
    a = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 4)
    e = a[:, 3].astype(np.int8).astype(np.float64)
    return a[:, :3].astype(np.float64) * (2.0 ** e)[:, None] / 255.0


def linear_to_srgb8(c):
    c = np.clip(c, 0.0, 1.0)
    s = np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1 / 2.4) - 0.055)
    return np.clip(np.round(s * 255.0), 0, 255).astype(np.uint8)


class Pages:
    """Shelf packer over 1024x1024 pages, filled in the order faces arrive (spatially sorted by the caller)."""

    def __init__(self):
        self.pages = [np.zeros((PAGE, PAGE, 4), dtype=np.uint8)]
        self.x = self.y = self.shelf = 0

    def place(self, w, h):
        if w > PAGE or h > PAGE:
            raise ValueError("lightmap larger than a page")
        if self.x + w > PAGE:
            self.x, self.y, self.shelf = 0, self.y + self.shelf, 0
        if self.y + h > PAGE:
            self.pages.append(np.zeros((PAGE, PAGE, 4), dtype=np.uint8))
            self.x = self.y = self.shelf = 0
        p, x, y = len(self.pages) - 1, self.x, self.y
        self.x += w
        self.shelf = max(self.shelf, h)
        return p, x, y

    def used_height(self, p):
        return PAGE if p < len(self.pages) - 1 else max(1, self.y + self.shelf)


def skybox_faces(bsp, ents):
    """Faces of the 3D skybox (the area holding sky_camera): Source draws them scaled around the map, a straight
    import would place a tiny city copy in the sky. Returns a set of face indices (empty when the map has none)."""
    cam = next((e for e in ents if e.get("classname") == "sky_camera"), None)
    if cam is None:
        return set()
    p = np.array([float(x) for x in cam.get("origin", "0 0 0").split()[:3]])
    nodes = np.frombuffer(bsp.lump(5), dtype=np.dtype([("plane", "<i4"), ("children", "<i4", 2), ("pad", "V24")]))
    leafs = np.frombuffer(bsp.lump(10), dtype=np.dtype([("contents", "<i4"), ("cluster", "<i2"), ("areaflags", "<i2"),
                                                         ("mins", "<i2", 3), ("maxs", "<i2", 3), ("firstface", "<u2"),
                                                         ("numfaces", "<u2"), ("rest", "V8")]))
    leaffaces = np.frombuffer(bsp.lump(16), dtype="<u2")
    n = 0
    while n >= 0:
        pl = bsp.planes[nodes[n]["plane"]]
        n = int(nodes[n]["children"][0 if np.dot(pl["normal"], p) - pl["dist"] >= 0 else 1])
    area = int(leafs[-n - 1]["areaflags"]) & 0x1FF
    out = set()
    for lf in leafs:
        if (int(lf["areaflags"]) & 0x1FF) == area:
            out.update(int(x) for x in leaffaces[lf["firstface"]:lf["firstface"] + lf["numfaces"]])
    return out


SURFACE_MATERIAL = {"glass": "Glass", "water": "Glass", "metal": "Metal", "wood": "Wood", "brick": "Brick", "tile": "Marble",
                    "stone": "Slate", "sand": "Sand", "dirt": "Ground", "grass": "Grass", "gravel": "Pebble",
                    "plaster": "Concrete", "concrete": "Concrete"}


def brush_surfaces(bsp_path, bsp, mats, entities=None):
    """One Roblox material name per exported collision brush (same order as bspcollision), from the brush's top
    face (else any visible side): footstep sounds and bullet impacts on BSP collision (Collision.WorldTrace)."""
    b = bspcollision.read(bsp_path)
    world = [i for i, _, _ in bspcollision.collision_brushes(b, entities)]  # same order as the exported brushes
    names = sorted(set(SURFACE_MATERIAL.values()))
    code = {n: i for i, n in enumerate(names)}
    out = bytearray()
    for i in world:
        br = b["brushes"][i]
        best, any_ = None, None
        for s in b["sides"][int(br["first"]):int(br["first"]) + int(br["num"])]:
            ti = int(s["texinfo"])
            if ti < 0 or s["bevel"]:
                continue
            info = mats.info(ti)
            if info["name"].startswith("tools/"):
                continue
            any_ = any_ or info
            if b["planes"]["n"][int(s["plane"])][2] > 0.7:
                best = info
                break
        info = best or any_
        out.append(code[SURFACE_MATERIAL.get((info and info["category"]) or "concrete", "Concrete")])
    return names, base64.b64encode(bytes(out)).decode()



# ---------------------------------------------------------------------------------------------------------------
# Textured mode (default when the material library is present): tiling replacement textures + BSP lighting as vertex
# colour. Faces whose lightmap varies are split along the lightmap grid so the light keeps its shape (shadows,
# gradients); flat-lit faces stay as they are. Format SBSPV2.
# ---------------------------------------------------------------------------------------------------------------
SEG = 4  # at most this many lightmap cells along a face's longest side
FLAT_VARIATION = 0.15  # relative luminance range under which a face's lightmap counts as uniform


def _cross(a, b):
    """Row-wise 3-vector cross product. Same result as np.cross for (...,3) arrays, without its per-call moveaxis /
    stack overhead (np.cross was ~20% of a utopia conversion: ~110k calls on small arrays)."""
    a = np.asarray(a)
    b = np.asarray(b)
    ax, ay, az = a[..., 0], a[..., 1], a[..., 2]
    bx, by, bz = b[..., 0], b[..., 1], b[..., 2]
    out = np.empty(np.broadcast(ax, bx).shape + (3,), dtype=np.result_type(a, b))
    out[..., 0] = ay * bz - az * by
    out[..., 1] = az * bx - ax * bz
    out[..., 2] = ax * by - ay * bx
    return out


def _srgb01(c):
    c = np.clip(np.asarray(c, dtype=np.float64), 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1 / 2.4) - 0.055)


def _clip(poly, axis, value, keep_greater):
    out = []
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        ina = (a[axis] >= value) if keep_greater else (a[axis] <= value)
        inb = (b[axis] >= value) if keep_greater else (b[axis] <= value)
        if ina:
            out.append(a)
        if ina != inb:
            k = (value - a[axis]) / (b[axis] - a[axis])
            out.append((a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k))
    return out


def _bilinear(lux, s, t):
    h, w = lux.shape[:2]
    s = np.clip(s, 0, w - 1)
    t = np.clip(t, 0, h - 1)
    s0 = np.floor(s).astype(int)
    t0 = np.floor(t).astype(int)
    s1 = np.minimum(s0 + 1, w - 1)
    t1 = np.minimum(t0 + 1, h - 1)
    fs = (s - s0)[:, None]
    ft = (t - t0)[:, None]
    return (lux[t0, s0] * (1 - fs) * (1 - ft) + lux[t0, s1] * fs * (1 - ft)
            + lux[t1, s0] * (1 - fs) * ft + lux[t1, s1] * fs * ft)


def build_textured(bsp, polys, owners, exposure, light, lib, texsize, report, prop_pieces=None):
    tex_index = {"__flat": 0}
    tex_entries = [None]
    for pc in prop_pieces or []:
        t = pc["tex"]
        key = "prop/" + pc["material"] if t else "__flat"
        if t and key not in tex_index:
            tex_index[key] = len(tex_entries)
            tex_entries.append({"name": key, "file": t["file"], "avg_linear": t["avg_linear"]})
        pc["texi"] = tex_index[key]
    faces_split = 0
    for p in polys:
        info = p["info"]
        entry = lib.pick(info) if lib else None
        key = entry["name"] if entry else "__flat"
        if key not in tex_index:
            tex_index[key] = len(tex_entries)
            tex_entries.append(entry)
        p["tex"] = tex_index[key]
        p["entry"] = entry

    batches = {}
    for p in polys:
        batches.setdefault((p["owner"], p["cell"], p["info"]["class"], p["tex"]), []).append(p)

    blob = bytearray()
    tex_meta = []
    for i, e in enumerate(tex_entries):
        if e is None:
            data = bytes([255, 255, 255, 255]) * 16
            tex_meta.append({"name": "__flat", "w": 4, "h": 4, "offset": len(blob), "bytes": len(data)})
        else:
            data = lib.pixels(e, texsize)
            tex_meta.append({"name": e["name"], "file": e["file"], "w": texsize, "h": texsize, "offset": len(blob),
                             "bytes": len(data)})
        blob += data

    def face_geometry(p):
        """-> list of (positions Nx3 Source, colours Nx3 sRGB01, uvs Nx2) sub-polygons."""
        nonlocal faces_split
        f = bsp.faces[p["fi"]]
        info = p["info"]
        ti = bsp.texinfo[p["ti"]]
        origin = owners[p["owner"]][3]
        v = p["v"] - origin  # model space (lightmap / texture vectors are in model space)
        w, h = int(f["lmsize"][0]) + 1, int(f["lmsize"][1]) + 1
        lit = f["lightofs"] >= 0 and not (info["flags"] & SURF_NOLIGHT) and f["lightofs"] + w * h * 4 <= len(light)
        lmv = ti["lm"].astype(np.float64)
        if lit:
            lux = decode_luxels(light[f["lightofs"]:f["lightofs"] + w * h * 4]).reshape(h, w, 3)
        else:
            lux = np.ones((1, 1, 3))
        if info["selfillum"]:
            lux = np.maximum(lux, 1.0 / max(exposure, 1e-3))
        pieces = []
        if lit:
            s = v @ lmv[0, :3] + lmv[0, 3] - f["lmmins"][0]
            t_ = v @ lmv[1, :3] + lmv[1, 3] - f["lmmins"][1]
            lum = lux.mean(axis=2)
            uniform = w * h <= 4 or (lum.max() - lum.min()) <= FLAT_VARIATION * max(lum.mean(), 1e-4)
            poly2 = list(zip(s.tolist(), t_.tolist()))
            if uniform:
                pieces.append(poly2)
            else:
                faces_split += 1
                k = max(1, math.ceil(max(w, h) / SEG))
                for s0 in range(0, w, k):
                    a = poly2
                    if s0 > 0:
                        a = _clip(a, 0, s0, True)
                    if s0 + k < w:
                        a = _clip(a, 0, s0 + k, False)
                    if len(a) < 3:
                        continue
                    for t0 in range(0, h, k):
                        b = a
                        if t0 > 0:
                            b = _clip(b, 1, t0, True)
                        if t0 + k < h:
                            b = _clip(b, 1, t0 + k, False)
                        b = [q for qi, q in enumerate(b) if abs(q[0] - b[qi - 1][0]) + abs(q[1] - b[qi - 1][1]) > 1e-4]
                        if len(b) >= 3:
                            pieces.append(b)
            plane = bsp.planes[f["planenum"]]
            A = np.array([lmv[0, :3], lmv[1, :3], plane["normal"].astype(np.float64)])
            Ainv = np.linalg.inv(A)
        else:
            pieces.append(None)
        out = []
        tex = ti["tex"].astype(np.float64)
        td = bsp.texdata[ti["texdata"]]
        tw, th = max(int(td["w"]), 1), max(int(td["h"]), 1)
        refl = np.array(info["refl"], dtype=np.float64)
        entry = p["entry"]
        water = info["class"] == "water"
        if entry is not None:
            tint = np.clip(_srgb01(refl) / np.maximum(_srgb01(entry["avg_linear"]), 1e-3), 0.3, 1.6)
            if water or entry.get("original"):
                tint = np.ones(3)  # original texture / water texture's own colour (the reflectivity may be the missing-texture purple)
        for piece in pieces:
            if piece is None:
                pos = v
                col_lin = np.ones((len(v), 3))
            else:
                st = np.array(piece, dtype=np.float64)
                if len(piece) == len(v) and len(pieces) == 1:
                    pos = v
                else:
                    b = np.stack([st[:, 0] + f["lmmins"][0] - lmv[0, 3], st[:, 1] + f["lmmins"][1] - lmv[1, 3],
                                  np.full(len(st), float(plane["dist"]))], axis=1)
                    pos = b @ Ainv.T
                col_lin = _bilinear(lux, st[:, 0], st[:, 1])
            if entry is not None:
                col = np.clip(_srgb01(col_lin * exposure) * tint, 0, 1)
                if water:
                    col = np.clip(col, 0.6, 1.0)  # water is barely shaded in Source (reflection / refraction)
                uv = np.stack([(pos @ tex[0, :3] + tex[0, 3]) / tw, (pos @ tex[1, :3] + tex[1, 3]) / th], axis=1)
            else:
                col = _srgb01(refl[None, :] * col_lin * exposure)
                # plain white texture: any UV draws the same, but real (non-constant) UVs keep importers'
                # tangent generation happy (all-equal UVs made Roblox's mesh import fail)
                uv = np.stack([(pos @ tex[0, :3] + tex[0, 3]) / tw, (pos @ tex[1, :3] + tex[1, 3]) / th], axis=1)
            out.append((pos + origin, col, uv))
        return out

    batch_meta = []
    glb_meshes = []
    name_counts = {}
    total_tris = 0
    for key, plist in batches.items():
        owner, cellk, cls, texi = key
        pos, cols, uvs, idx = [], [], [], []
        group_i = 0

        def flush():
            nonlocal pos, cols, uvs, idx, group_i, total_tris
            if not idx:
                return
            P = np.array(pos, dtype=np.float64)
            lo, hi = P.min(axis=0), P.max(axis=0)
            centre = (lo + hi) / 2
            rel = (P - centre).astype("<f4")
            U = np.array(uvs, dtype="<f4")
            C = np.clip(np.round(np.array(cols) * 255), 0, 255).astype("u1")
            C = np.concatenate([C, np.full((len(C), 1), 255, dtype="u1")], axis=1)
            I = np.array(idx, dtype="<u4")
            # drop zero-area triangles (clipping along the lightmap grid can leave slivers); importers reject them
            tri = rel[I]
            area = np.linalg.norm(_cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
            I = I[area > 1e-7]
            if len(I) == 0:
                pos, cols, uvs, idx = [], [], [], []
                return
            ent = owners[owner][2]
            meta = {"class": cls, "tex": texi, "v": len(P), "t": len(I), "offset": len(blob),
                    "centre": [round(float(x), 5) for x in centre], "size": [round(float(x), 5) for x in (hi - lo)],
                    "cell": list(cellk)}
            if ent is not None:
                eid = entity_id(ent)
                meta["entity"] = {"classname": ent.get("classname", ""), "id": eid,
                                  "targetname": ent.get("targetname", ""), "model": ent.get("model", "")}
                ra = float(ent.get("renderamt", 255) or 255)
                if ra < 255 and cls != "jailglass":  # render alpha on a brush entity (boost walls, see-through panels): drawn see-through
                    meta["class"] = "translucent"
                    meta["alpha"] = round(max(ra / 255.0, 0.3), 3)
                n = name_counts.get(eid, 0)
                name_counts[eid] = n + 1
                meta["name"] = f"{ent.get('classname', '')}_{eid}_{n}"
            if "name" not in meta:
                meta["name"] = f"{cls}_{len(batch_meta) + 1}"
            blob.extend(rel.tobytes() + U.tobytes() + C.tobytes() + I.tobytes())
            batch_meta.append(meta)
            # baked mesh for publishing (glTF): Roblox's importer turns glTF scenes 180 degrees about Y (glTF faces +Z,
            # Roblox -Z), so X and Z are pre-negated (a rotation: winding unchanged)
            nrm = np.zeros_like(rel)
            tri = rel[I]
            fn = _cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
            for k in range(3):
                np.add.at(nrm, I[:, k], fn)
            ln = np.linalg.norm(nrm, axis=1, keepdims=True)
            nrm = np.where(ln > 1e-9, nrm / np.maximum(ln, 1e-9), np.array([0.0, 1.0, 0.0], dtype="<f4"))
            mir = np.array([-1.0, 1.0, -1.0], dtype="<f4")
            glb_meshes.append({"name": meta["name"], "positions": rel * mir, "normals": nrm * mir, "uvs": U,
                               "colors": C, "indices": I, "translation": centre * mir,
                               "image_key": tex_meta[texi]["name"], "tex": texi})
            total_tris += len(I)
            group_i += 1
            pos, cols, uvs, idx = [], [], [], []

        for p in plist:
            f = bsp.faces[p["fi"]]
            plane_n = bsp.planes[f["planenum"]]["normal"].astype(np.float64)
            # the face normal is the plane normal whatever dface_t.side says (vertex order: clockwise from the front)
            rn = to_roblox(plane_n) * 16.0
            for spos, scol, suv in face_geometry(p):
                n = len(spos)
                if len(idx) + n - 2 > MAX_TRIS:
                    flush()
                rv = to_roblox(spos)
                base = len(pos)
                pos.extend(rv.tolist())
                cols.extend(scol.tolist())
                uvs.extend(suv.tolist())
                # fan triangulation, wound so each geometric normal matches the plane (one vectorised cross per face)
                g = _cross(rv[1:n - 1] - rv[0], rv[2:n] - rv[0])
                flip = (g @ rn) < 0
                for k in range(1, n - 1):
                    if flip[k - 1]:
                        idx.append((base, base + k + 1, base + k))
                    else:
                        idx.append((base, base + k, base + k + 1))
        flush()

    # packed models: triangles as they are (model UVs, the model's own texture), lit flat at the map's exposure
    groups = {}
    for pc in prop_pieces or []:
        cls = "glass" if pc["tex"] and pc["tex"]["translucent"] else "opaque"
        c = pc["P"].mean(axis=0)
        cellk = tuple(int(math.floor(x / report.get("cell", 4096.0))) for x in c)
        groups.setdefault((pc["owner"], cellk, cls, pc["texi"]), []).append(pc)
    prop_col = float(_srgb01(np.array([min(0.6 * exposure, 1.0)]))[0])
    for (owner, cellk, cls, texi), plist in groups.items():
        pos, cols, uvs, idx = [], [], [], []
        for pc in plist:
            rv = to_roblox(pc["P"])
            rn = to_roblox(pc["N"])
            T = pc["T"]
            g = _cross(rv[T[:, 1]] - rv[T[:, 0]], rv[T[:, 2]] - rv[T[:, 0]])
            flip = np.einsum("ij,ij->i", g, rn[T].sum(axis=1)) < 0
            T = T.copy()
            T[flip] = T[flip][:, [0, 2, 1]]
            base = len(pos)
            pos.extend(rv.tolist())
            cols.extend([[prop_col] * 3] * len(rv))
            uvs.extend(pc["UV"].tolist())
            idx.extend((T + base).tolist())
        ent = owners[owner][2]
        P = np.array(pos, dtype=np.float64)
        lo, hi = P.min(axis=0), P.max(axis=0)
        centre = (lo + hi) / 2
        rel = (P - centre).astype("<f4")
        U = np.array(uvs, dtype="<f4")
        C = np.clip(np.round(np.array(cols) * 255), 0, 255).astype("u1")
        C = np.concatenate([C, np.full((len(C), 1), 255, dtype="u1")], axis=1)
        I = np.array(idx, dtype="<u4")
        tri = rel[I]
        fn = _cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        keep = np.linalg.norm(fn, axis=1) > 1e-7
        I, fn = I[keep], fn[keep]
        if len(I) == 0:
            continue
        meta = {"class": cls, "tex": texi, "v": len(P), "t": len(I), "offset": len(blob), "prop": True,
                "centre": [round(float(x), 5) for x in centre], "size": [round(float(x), 5) for x in (hi - lo)],
                "cell": list(cellk)}
        if ent is not None:
            eid = entity_id(ent)
            meta["entity"] = {"classname": ent.get("classname", ""), "id": eid, "targetname": ent.get("targetname", ""),
                              "model": ent.get("model", ""), "parentname": ent.get("parentname", "")}
            n = name_counts.get(eid, 0)
            name_counts[eid] = n + 1
            meta["name"] = f"{ent.get('classname', '')}_{eid}_{n}"
        else:
            meta["name"] = f"prop_{len(batch_meta) + 1}"
        blob.extend(rel.tobytes() + U.tobytes() + C.tobytes() + I.tobytes())
        batch_meta.append(meta)
        nrm = np.zeros_like(rel)
        for k in range(3):
            np.add.at(nrm, I[:, k], fn)
        ln = np.linalg.norm(nrm, axis=1, keepdims=True)
        nrm = np.where(ln > 1e-9, nrm / np.maximum(ln, 1e-9), np.array([0.0, 1.0, 0.0], dtype="<f4"))
        mir = np.array([-1.0, 1.0, -1.0], dtype="<f4")
        glb_meshes.append({"name": meta["name"], "positions": rel * mir, "normals": nrm * mir, "uvs": U, "colors": C,
                           "indices": I, "translation": centre * mir, "image_key": tex_meta[texi]["name"], "tex": texi,
                           "prop": True})
        total_tris += len(I)
    report["textured"] = {"textures": len(tex_meta) - 1, "faces_split_for_lighting": faces_split,
                          "texture_size": texsize, "replaced_materials": sorted({p["info"]["name"] + " -> " + p["entry"]["name"]
                                                                                  for p in polys if p["entry"]})[:400]}
    report["_glb_meshes"] = glb_meshes
    report["_tex_entries"] = tex_entries
    return blob, tex_meta, batch_meta


PUBLISH = None  # set by main(): fn(folder, files) -> asset ids
GLB_LIMIT = 3_000_000  # bytes per baked file (big imports fail at random on Roblox's side: small files publish reliably)
GLB_MAX_MESHES = 25  # meshes per baked file


def write_baked(folder, name, meshes, tex_entries):
    """The visual meshes as glTF binaries ready to publish as Model assets: <map>_visual_<n>.glb, split under the
    upload limit. Each glb node = one MeshPart named like the SourceVisual batch (the runtime matches them by name)."""
    import io
    from PIL import Image
    images = {}
    for e in tex_entries:
        if e is None:
            b = io.BytesIO()
            Image.new("RGB", (4, 4), (255, 255, 255)).save(b, "PNG")
            images["__flat"] = b.getvalue()
        else:
            images[e["name"]] = open(os.path.join(LIBRARY_ROOT, e["file"]), "rb").read()
    for old in os.listdir(folder):
        if old.startswith((f"{name}_visual_", f"{name}_props_")) and old.endswith(".glb"):
            os.remove(os.path.join(folder, old))
    files, chunk, size, used = [], [], 0, set()
    kind = ["visual", 0]

    def emit():
        nonlocal chunk, size, used
        if not chunk:
            return
        kind[1] += 1
        path = os.path.join(folder, f"{name}_{kind[0]}_{kind[1]}.glb")
        for m in chunk:
            m["image"] = images[m["image_key"]]
        glb.write(path, chunk)
        files.append({"file": os.path.basename(path), "bytes": os.path.getsize(path), "meshes": [m["name"] for m in chunk],
                      "_meshes": list(chunk)})
        chunk, size, used = [], 0, set()

    # brush geometry first, then packed models in their own <map>_props_<n>.glb files (publishable on their own)
    meshes = [m for m in meshes if not m.get("prop")] + [m for m in meshes if m.get("prop")]
    for m in meshes:
        if m.get("prop") and kind[0] == "visual":
            emit()
            kind[0], kind[1] = "props", 0
        msize = m["positions"].nbytes * 2 + m["uvs"].nbytes + m["colors"].nbytes + m["indices"].nbytes
        isize = 0 if m["image_key"] in used else len(images[m["image_key"]])
        if chunk and (size + msize + isize > GLB_LIMIT or len(chunk) >= GLB_MAX_MESHES):
            emit()
            isize = len(images[m["image_key"]])
        chunk.append(m)
        used.add(m["image_key"])
        size += msize + isize
    emit()
    return files


def publish_baked(folder, name, files, upload_one):
    """Publishes every baked file; a file Roblox keeps refusing is split in two and its halves published instead.
    upload_one(path, display_name) -> asset id, raising RuntimeError on failure."""
    import glb as _glb
    ids = []
    queue = list(files)
    while queue:
        f = queue.pop(0)
        path = os.path.join(folder, f["file"])
        print(f"..publishing {f['file']} ({f['bytes'] / 1e6:.1f} MB)", flush=True)
        try:
            ids.append(upload_one(path, os.path.splitext(f["file"])[0]))
            continue
        except RuntimeError as e:
            meshes = f.get("_meshes")
            if not meshes or len(meshes) < 2:
                raise
            print(f"  Roblox refused it ({str(e)[:80]}); splitting it in two")
        half = len(meshes) // 2
        parts = []
        for k, part in enumerate((meshes[:half], meshes[half:])):
            fn = f"{os.path.splitext(f['file'])[0]}{'ab'[k]}.glb"
            _glb.write(os.path.join(folder, fn), part)
            parts.append({"file": fn, "bytes": os.path.getsize(os.path.join(folder, fn)), "meshes": [m["name"] for m in part],
                          "_meshes": part})
        queue[0:0] = parts
    return ids

def convert(bsp_path, out_dir, cell=4096.0, exposure=None, textures=True, texsize=512, original_textures=True):
    t0 = time.time()
    name = os.path.splitext(os.path.basename(bsp_path))[0]
    bsp = BspFile(bsp_path)
    mats = Materials(bsp)
    ents = bsp.entities()
    light = bsp.lighting
    report = {"map": name, "bsp_version": bsp.version, "lighting": bsp.lighting_kind, "faces_total": int(len(bsp.faces)),
              "skipped": {}, "displacement_faces": 0, "unsupported_entities": {}, "materials": {}}

    # -- which faces belong to what: world (model 0) or a visible brush entity
    owners = []  # (first, count, entity dict or None, origin)
    m0 = bsp.models[0]
    owners.append((int(m0["firstface"]), int(m0["numfaces"]), None, np.zeros(3)))
    entity_rows = []
    for ei, e in enumerate(ents):
        e["_index"] = ei
        cls = e.get("classname", "")
        model = e.get("model", "")
        row = {k: v for k, v in e.items() if k not in ("_outputs", "_index")}
        row["outputs"] = [[k, v.replace("\x1b", ",")] for k, v in e.get("_outputs", [])]
        entity_rows.append(row)
        if model.startswith("*"):
            mi = int(model[1:])
            if cls in VISIBLE_BRUSH_ENTITIES and mi < len(bsp.models):
                m = bsp.models[mi]
                origin = np.array([float(x) for x in e.get("origin", "0 0 0").split()[:3]] + [0, 0, 0])[:3]
                owners.append((int(m["firstface"]), int(m["numfaces"]), e, origin))
            elif not cls.startswith(("trigger_", "func_buyzone", "func_bomb_target", "func_hostage_rescue",
                                     "func_clip", "func_areaportal", "func_occluder", "func_ladder", "func_precipitation",
                                     "func_dustmotes", "func_smokevolume", "func_no_defuse", "func_nav_")):
                report["unsupported_entities"][cls] = report["unsupported_entities"].get(cls, 0) + 1

    # -- jail glass: barriers a jail button opens, every glass face around them, glass of jail-named entities
    jail_idx, jail_boxes = jail_barriers(bsp, ents)
    report["jail_barriers"] = len(jail_idx)

    # -- polygons
    sky3d = skybox_faces(bsp, ents)
    report["skybox_3d_faces"] = len(sky3d)
    polys = []  # dicts: owner, cls, verts (N,3 Source), lm info, colour
    for oi, (first, count, ent, origin) in enumerate(owners):
        for fi in range(first, first + count):
            f = bsp.faces[fi]
            ti = int(f["texinfo"])
            if ti < 0:
                continue
            info = mats.info(ti)
            report["materials"].setdefault(info["name"], {"class": info["class"], "category": info["category"], "faces": 0})
            report["materials"][info["name"]]["faces"] += 1
            if info["class"] == "skip":
                report["skipped"][info["name"]] = report["skipped"].get(info["name"], 0) + 1
                continue
            if oi == 0 and fi in sky3d:
                continue
            if f["dispinfo"] >= 0:
                report["displacement_faces"] += 1
                continue
            if ent is not None and ent.get("classname", "") in ("func_button", "func_rot_button", "momentary_rot_button") \
                    and info["class"] == "opaque":
                info = dict(info, category="button")  # visible buttons: the library's button texture (button_default)
            v = bsp.face_polygon(fi) + origin
            if len(v) < 3:
                continue
            if ent is not None and ent.get("_index") in jail_idx:
                info = dict(info, **{"class": "jailglass"})
            elif (info["class"] in ("glass", "translucent") or SEE_THROUGH.search(info["name"])) and (
                    ent is not None and JAIL_NAME.search(ent.get("targetname", ""))
                    or any(np.all(v.mean(axis=0) >= lo) and np.all(v.mean(axis=0) <= hi) for lo, hi in jail_boxes)):
                info = dict(info, **{"class": "jailglass"})
            polys.append({"owner": oi, "fi": fi, "ti": ti, "info": info, "v": v})

    # -- spatial order: owner, then cell, then render class (so pages fill region by region)
    def cell_of(p):
        c = p["v"].mean(axis=0)
        return tuple(int(math.floor(x / cell)) for x in c)

    for p in polys:
        p["cell"] = cell_of(p)
    polys.sort(key=lambda p: (p["owner"], p["cell"], p["info"]["class"]))
    report["visible_faces"] = len(polys)
    report["cell"] = cell

    # -- packed models (static props, prop_* entities): visual pieces + convex collision hulls
    try:
        prop_pieces, prop_hulls, report["props"] = _props.collect(bsp, ents, out_dir)
    except Exception as ex:  # noqa: BLE001  (a broken model must not stop the map)
        prop_pieces, prop_hulls, report["props"] = [], [], {"error": str(ex)[:200]}
    for pc in prop_pieces:
        ent = pc["entity"]
        if ent is not None:
            pc["owner"] = next((i for i, o in enumerate(owners) if o[2] is ent), None)
            if pc["owner"] is None:
                owners.append((0, 0, ent, np.zeros(3)))
                pc["owner"] = len(owners) - 1
        else:
            pc["owner"] = 0
    report["_prop_hulls"] = [h for h in (_props.hull_planes(x) for x in prop_hulls) if h]
    report["_prop_pieces"] = prop_pieces

    # -- auto exposure: scale so the brightest 10% of lit, coloured surface area sits at AUTO_TARGET (linear)
    if exposure is None:
        samples = []
        for p in polys:
            f = bsp.faces[p["fi"]]
            w, h = int(f["lmsize"][0]) + 1, int(f["lmsize"][1]) + 1
            if f["lightofs"] >= 0 and f["lightofs"] + w * h * 4 <= len(light):
                lum = decode_luxels(light[f["lightofs"]:f["lightofs"] + w * h * 4]).mean(axis=1)
                samples.append(lum * float(np.mean(p["info"]["refl"])))
        allv = np.concatenate(samples) if samples else np.array([0.25])
        p90 = float(np.percentile(allv, 90)) or 0.25
        exposure = min(max(AUTO_TARGET / p90, 1.0), 4.0)  # clamp: keeps bright spots from blowing out
        report["auto_exposure"] = {"p90_linear": p90, "exposure": exposure}

    lib = None
    if textures:
        lib = texlib.Library.load(LIBRARY_ROOT)
        if lib is None:
            print(f"  (no material library at {LIBRARY_ROOT}: flat colours + lightmap atlas)")
        if original_textures:  # the map's own textures (pakfile VMT -> $basetexture VTF); library only as fallback
            import origtex
            lib = origtex.OriginalTextures(bsp, os.path.join(out_dir, name, "orig_textures"), lib)
            report["original_textures"] = lib.stats
    if lib is None:
        report.pop("_prop_pieces", None)
    if lib is not None:
        blob, tex_meta, batch_meta = build_textured(bsp, polys, owners, exposure, light, lib, texsize, report,
                                                    report.pop("_prop_pieces", None))
        return finish(bsp_path, bsp, name, out_dir, report, entity_rows, exposure, t0, mats, blob, batch_meta,
                      {"format": FORMAT_V2, "textures": tex_meta})

    # -- lighting: each face's style-0 lightmap x flat material colour, packed into pages
    pages = Pages()
    for p in polys:
        f = bsp.faces[p["fi"]]
        info = p["info"]
        refl = np.array(info["refl"], dtype=np.float64)
        w, h = int(f["lmsize"][0]) + 1, int(f["lmsize"][1]) + 1
        lit = f["lightofs"] >= 0 and not (info["flags"] & SURF_NOLIGHT) and w > 0 and h > 0 \
            and f["lightofs"] + w * h * 4 <= len(light)
        if lit:
            lux = decode_luxels(light[f["lightofs"]:f["lightofs"] + w * h * 4]).reshape(h, w, 3)
        else:
            w = h = 1
            lux = np.full((1, 1, 3), 1.0)
        if info["selfillum"]:
            lux = np.maximum(lux, 1.0)
        rgb = linear_to_srgb8(refl[None, None, :] * lux * exposure)
        # 1-luxel border (copy of the edge) so bilinear filtering never reads a neighbour
        rgb = np.pad(rgb, ((1, 1), (1, 1), (0, 0)), mode="edge")
        pi, x, y = pages.place(w + 2, h + 2)
        pages.pages[pi][y:y + h + 2, x:x + w + 2, :3] = rgb
        pages.pages[pi][y:y + h + 2, x:x + w + 2, 3] = 255
        p["page"], p["lm"] = pi, (x + 1, y + 1, w, h, lit)

    # -- batches: (owner, cell, class, page), split by triangle budget
    batches = {}
    for p in polys:
        key = (p["owner"], p["cell"], p["info"]["class"], p["page"])
        batches.setdefault(key, []).append(p)

    blob = bytearray()
    page_meta = []
    for pi, img in enumerate(pages.pages):
        hgt = pages.used_height(pi)
        hp = 1 << max(0, math.ceil(math.log2(hgt)))
        data = img[:hp].tobytes()
        page_meta.append({"w": PAGE, "h": hp, "offset": len(blob), "bytes": len(data)})
        blob += data

    batch_meta = []
    for key, plist in batches.items():
        owner, cellk, cls, pi = key
        hp = page_meta[pi]["h"]
        groups, cur, tris = [], [], 0
        for p in plist:
            n = len(p["v"]) - 2
            if tris + n > MAX_TRIS and cur:
                groups.append(cur)
                cur, tris = [], 0
            cur.append(p)
            tris += n
        if cur:
            groups.append(cur)
        for gi, group in enumerate(groups):
            pos, uvs, idx = [], [], []
            for p in group:
                f = bsp.faces[p["fi"]]
                lmv = bsp.texinfo[p["ti"]]["lm"]
                x0, y0, w, h, lit = p["lm"]
                v = p["v"]
                base = len(pos)
                if lit:
                    s = v @ lmv[0, :3] + lmv[0, 3] - f["lmmins"][0]
                    t = v @ lmv[1, :3] + lmv[1, 3] - f["lmmins"][1]
                    u = (x0 + s + 0.5) / PAGE
                    vv = (y0 + t + 0.5) / hp
                else:
                    u = np.full(len(v), (x0 + 0.5) / PAGE)
                    vv = np.full(len(v), (y0 + 0.5) / hp)
                rv = to_roblox(v)
                pos.extend(rv.tolist())
                uvs.extend(np.stack([u, vv], axis=1).tolist())
                # fan triangulation of the convex face, wound so the geometric normal matches the plane
                plane_n = bsp.planes[f["planenum"]]["normal"].astype(np.float64)
                # the face normal is the plane normal whatever dface_t.side says
                rn = to_roblox(plane_n) * 16.0
                for k in range(1, len(v) - 1):
                    a, b, c = 0, k, k + 1
                    gn = _cross(rv[b] - rv[a], rv[c] - rv[a])
                    if np.dot(gn, rn) < 0:
                        b, c = c, b
                    idx.append((base + a, base + b, base + c))
            P = np.array(pos, dtype=np.float64)
            lo, hi = P.min(axis=0), P.max(axis=0)
            centre = (lo + hi) / 2
            rel = (P - centre).astype("<f4")
            U = np.array(uvs, dtype="<f4")
            I = np.array(idx, dtype="<u4")
            ent = owners[owner][2]
            meta = {"class": cls, "page": pi, "v": len(P), "t": len(I), "offset": len(blob),
                    "centre": [round(float(x), 5) for x in centre], "size": [round(float(x), 5) for x in (hi - lo)],
                    "cell": list(cellk)}
            if ent is not None:
                eid = entity_id(ent)
                meta["entity"] = {"classname": ent.get("classname", ""), "id": eid,
                                  "targetname": ent.get("targetname", ""), "model": ent.get("model", "")}
                meta["name"] = f"{ent.get('classname', '')}_{eid}_{gi}_{len(batch_meta)}"
            blob += rel.tobytes() + U.tobytes() + I.tobytes()
            batch_meta.append(meta)

    return finish(bsp_path, bsp, name, out_dir, report, entity_rows, exposure, t0, mats, blob, batch_meta,
                  {"format": FORMAT, "pages": page_meta})


def finish(bsp_path, bsp, name, out_dir, report, entity_rows, exposure, t0, mats, blob, batch_meta, extra):
    cell = report.get("cell")
    # -- package
    compressed = zlib.compress(bytes(blob), 9)
    encoded = base64.b64encode(compressed).decode("ascii")
    adler = zlib.adler32(bytes(blob)) & 0xFFFFFFFF
    report.update({
        "visible_faces": report.get("visible_faces"), "batches": len(batch_meta), "pages": len(extra.get("pages", extra.get("textures", []))),
        "triangles": int(sum(b["t"] for b in batch_meta)), "vertices": int(sum(b["v"] for b in batch_meta)),
        "blob_bytes": len(blob), "compressed_bytes": len(compressed), "encoded_chars": len(encoded),
        "batches_by_class": {}, "convert_seconds": None,
    })
    for b in batch_meta:
        report["batches_by_class"][b["class"]] = report["batches_by_class"].get(b["class"], 0) + 1
    meta = {"map": name, "lighting": bsp.lighting_kind, "exposure": exposure, "cell": cell,
            "batches": batch_meta, "adler32": adler, "bytes": len(blob), **extra}

    prop_hulls = report.pop("_prop_hulls", None) or []
    raw_ents = bsp.entities()
    coll_encoded, coll_report = bspcollision.build(bsp_path, prop_hulls, raw_ents)
    report["collision"] = coll_report
    report["convert_seconds"] = round(time.time() - t0, 2)

    surf_names, surf_codes = brush_surfaces(bsp_path, bsp, mats, raw_ents)
    if prop_hulls:  # one material per prop hull brush (appended after the world brushes)
        surf_codes = base64.b64encode(base64.b64decode(surf_codes)
                                      + bytes([surf_names.index("Concrete")]) * len(prop_hulls)).decode()
    bc = bspcollision.read(bsp_path)
    surf_src = ("-- SourceSurfaces: the Roblox material of each SourceCollision brush (footsteps, impacts). tools/bsp_converter.\n"
                f"return {{ Names = {{{', '.join(repr(n).replace(chr(39), chr(34)) for n in surf_names)}}}, Codes = \"{surf_codes}\" }}\n")
    map_xml, folder_attrs, map_summary = mapfolder.build(bsp, name, entity_rows, exposure, linear_to_srgb8, decode_luxels, bc=bc)
    report["map"] = map_summary
    map_xml += _module("SourceSurfaces", surf_src)
    missing = _props.missing_placements(bsp, raw_ents)
    if missing:
        map_xml += _module("MissingProps", "-- MissingProps: stock game models this map uses that are not in its pakfile (tools/bsp_converter\n"
                           "-- props.missing_placements). Filled from ServerStorage.PropLibrary when the map loads (Core.PropLibrary).\n"
                           f"return game:GetService(\"HttpService\"):JSONDecode([==[{json.dumps(missing, separators=(',', ':'))}]==])\n")
    report["missing_prop_placements"] = len(missing)
    import water as _water
    water_src, n_water = _water.module_source(bc, entity_rows)
    if water_src:
        map_xml += _module("SourceWater", water_src)
    report["water_brushes"] = n_water
    folder = os.path.join(out_dir, name)
    os.makedirs(folder, exist_ok=True)
    glb_meshes = report.pop("_glb_meshes", None)
    tex_entries = report.pop("_tex_entries", None)
    if glb_meshes:
        report["baked_files"] = write_baked(folder, name, glb_meshes, tex_entries)
        ids = PUBLISH(folder, report["baked_files"]) if PUBLISH else None
        if ids:
            report["baked_asset_ids"] = ids
            map_xml += _module("SourceVisualAssets", "-- Published baked visual meshes (tools/bsp_converter). The game inserts them\n"
                               f"-- when the map loads (Source.BspConverter.InstallBaked).\nreturn {{ {', '.join(str(i) for i in ids)} }}\n")
    report["convert_seconds"] = round(time.time() - t0, 2)
    xml = package_xml(name, meta, encoded, coll_encoded, coll_report, entity_rows, map_xml, folder_attrs)
    out = os.path.join(out_dir, name, f"{name}_package.rbxmx")
    with open(out, "w", encoding="utf-8") as fo:
        fo.write(xml)
    # the collision module alone, for collision-only updates of a published package (swap SourceCollision)
    with open(os.path.join(out_dir, name, f"{name}_collision.rbxmx"), "w", encoding="utf-8") as fo:
        fo.write(bspcollision.standalone_rbxmx(coll_encoded, coll_report))
    for f in report.get("baked_files", []):
        f.pop("_meshes", None)
    with open(os.path.join(out_dir, name, f"{name}_report.json"), "w") as fo:
        json.dump(report, fo, indent=1)
    return out, report


def _cdata(s):
    return s.replace("]]>", "]]]]><![CDATA[>")


def _module(name, source, children="", ref=[0]):
    ref[0] += 1
    return (f'<Item class="ModuleScript" referent="RBXBC{ref[0]}"><Properties><string name="Name">{name}</string>'
            f'<ProtectedString name="Source"><![CDATA[{_cdata(source)}]]></ProtectedString></Properties>{children}</Item>')


def package_xml(name, meta, encoded, coll_encoded, coll_report, entity_rows, map_xml="", folder_attrs=None):
    chunks = [encoded[i:i + CHUNK] for i in range(0, len(encoded), CHUNK)]
    kids = "".join(_module(f"Data{i + 1}", f'-- part {i + 1} of the base64 visual data\nreturn "{c}"\n')
                   for i, c in enumerate(chunks))
    data_expr = " .. ".join(f"require(script.Data{i + 1})" for i in range(len(chunks)))
    meta_json = json.dumps(meta, separators=(",", ":"))
    visual_src = ("-- SourceVisual: compiled BSP render faces, batched, with baked lighting pages (tools/bsp_converter).\n"
                  "-- Built into MeshParts on the client by ReplicatedStorage.Source.BspConverter. Do not edit.\n"
                  f"return {{ Meta = [==[{meta_json}]==], Data = {data_expr} }}\n")
    visual = _module("SourceVisual", visual_src, kids)
    ent_json = json.dumps(entity_rows, separators=(",", ":"))
    ent_chunks = [ent_json[i:i + CHUNK] for i in range(0, len(ent_json), CHUNK)]
    ent_kids = "".join(_module(f"Data{i + 1}", f"return [==[{c}]==]\n") for i, c in enumerate(ent_chunks))
    ent_expr = " .. ".join(f"require(script.Data{i + 1})" for i in range(len(ent_chunks)))
    entities = _module("SourceEntities", "-- SourceEntities: every BSP entity (keys + I/O outputs) as JSON.\n"
                       f"return {{ Json = {ent_expr} }}\n", ent_kids)
    collision = bspcollision.module_item_xml(coll_encoded, coll_report)
    return ('<roblox xmlns:xmime="http://www.w3.org/2005/05/xmlmime" version="4"><Item class="Folder" referent="RBXBC0">'
            f'<Properties><string name="Name">{name}</string>{mapfolder.attributes(folder_attrs) if folder_attrs else ""}'
            f'</Properties>{visual}{collision}{entities}{map_xml}</Item></roblox>')


CSGO_MAP_DIRS = [os.path.join(d, r"steamapps\common\Counter-Strike Global Offensive\csgo\maps") for d in (
    r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam", r"D:\Steam", r"D:\SteamLibrary", r"E:\SteamLibrary")]


def find_bsp(raw):
    """Turns whatever the user dropped / typed into a .bsp path: strips quotes, PowerShell's `& '...'`, file:// and
    whitespace; accepts a folder (its .bsp, if exactly one), a path without .bsp, or a bare map name (searched in the
    output-free CS:GO maps folders, workshop included). Returns None when nothing matches."""
    if not raw:
        return None
    p = raw.strip()
    if p.startswith("& "):
        p = p[2:].strip()
    p = p.strip().strip('"').strip("'").strip()
    if p.lower().startswith("file:///"):
        p = p[8:]
    p = os.path.expandvars(os.path.expanduser(p))
    cands = [p, p + ".bsp"]
    if os.path.isdir(p):
        found = [os.path.join(p, f) for f in os.listdir(p) if f.lower().endswith(".bsp")]
        if len(found) == 1:
            return os.path.abspath(found[0])
    for c in cands:
        if os.path.isfile(c) and c.lower().endswith(".bsp"):
            return os.path.abspath(c)
    name = os.path.basename(p)
    if name and os.sep not in p and "/" not in p:
        want = name.lower() if name.lower().endswith(".bsp") else name.lower() + ".bsp"
        for d in CSGO_MAP_DIRS + [os.path.join(ROOT, "maps"), os.getcwd()]:
            if not os.path.isdir(d):
                continue
            for dp, _, fn in os.walk(d):
                for f in fn:
                    if f.lower() == want:
                        return os.path.join(dp, f)
    if os.path.isfile(p) and p.lower().endswith(".bz2"):
        print("That is a compressed map (.bsp.bz2): extract it first (7-Zip), then drag the .bsp.")
    return None


def main():
    """No arguments: asks for the BSP. With arguments: convert.py <map.bsp> [out_dir] [--cell N] [--exposure X]
    [--no-textures] [--no-publish] [--texsize 512] [--library-textures] [--asset-ids id1,id2,..].
    Defaults: the map's own textures at 512, output in output/<map>/."""
    global PUBLISH
    flags = {a for a in sys.argv[1:] if a in ("--no-textures", "--no-publish", "--original-textures", "--library-textures")}
    rest = [a for a in sys.argv[1:] if a not in flags]
    opts, args, i = {}, [], 0
    while i < len(rest):  # --name value pairs; everything else is positional (bsp, out_dir)
        if rest[i].startswith("--") and i + 1 < len(rest):
            opts[rest[i]] = rest[i + 1]
            i += 2
        else:
            args.append(rest[i])
            i += 1
    cell = float(opts.get("--cell", 4096))
    exposure = float(opts["--exposure"]) if "--exposure" in opts else None
    texsize = int(opts.get("--texsize", 512))
    out_dir = None
    if args:
        path = find_bsp(args[0])
        if not path and len(args) > 1:  # an unquoted path with spaces arrives split into several arguments
            path = find_bsp(" ".join(args))
            args = [path or args[0]]
        out_dir = args[1] if len(args) > 1 else None
    else:
        raw = input("Enter BSP location (drag the .bsp here, or type a map name): ")
        path = find_bsp(raw)
    if not path:
        shown = args[0] if args else raw
        print(f"Could not find a .bsp from: {shown!r}")
        print("Drag the .bsp file itself onto convert.bat, or paste its full path (quotes are fine),")
        print("or type just the map name (e.g. surf_utopia_v3) to search the CS:GO maps folders.")
        return 1
    print(f"..file       {path}")
    out_dir = out_dir or os.path.join(REPO, "output")
    if "--asset-ids" in opts:  # meshes already published elsewhere (e.g. through Studio), in baked_files order
        given = [int(x) for x in opts["--asset-ids"].split(",") if x.strip()]
        PUBLISH = lambda folder, files: (given if len(given) == len(files) else  # noqa: E731
                                         sys.exit(f"--asset-ids has {len(given)} ids, the map has {len(files)} mesh files"))
    elif "--no-publish" not in flags:
        import upload
        cfg = upload.load_config(ask=False)  # publishing is opt-in: setup_publishing.bat (game owner only)
        if not cfg:
            print("..publishing off (no config.json): fine for testing; the owner publishes the meshes later.")
        if cfg:
            PUBLISH = lambda folder, files: publish_baked(  # noqa: E731
                folder, None, files, lambda path, display: upload.upload_with_retry(path, cfg, display))
    name = os.path.splitext(os.path.basename(path))[0]
    print(f"..converting {name}")
    out, rep = convert(path, out_dir, cell, exposure, textures="--no-textures" not in flags, texsize=texsize,
                       original_textures="--library-textures" not in flags)
    m = rep["map"]
    print(f"..geometry   {rep['batches']} meshes, {rep['triangles']} triangles ({rep['visible_faces']} BSP faces)")
    if rep.get("textured"):
        print(f"..materials  {rep['textured']['textures']} library textures, BSP lighting baked into the meshes")
    print(f"..collision  {rep['collision'].get('brushes', '?')} brushes, {rep.get('water_brushes', 0)} water volumes")
    print(f"..entities   {m['triggers']} triggers/buttons, {m['entity_solids']} doors/brushes, "
          f"{sum(m['spawns'].values())} spawns, {m['light_probes']} light probes")
    if rep.get("baked_asset_ids"):
        print(f"..published  {len(rep['baked_asset_ids'])} mesh asset(s): {rep['baked_asset_ids']}")
    elif rep.get("baked_files"):
        print("..not published: the map will build its meshes on each player's device instead (slower).")
    print()
    print("Completed.")
    print(f"  {out}")
    print("Drag that file into Roblox Studio and put it in ServerStorage > BspPackages. Done.")
    return 0


if __name__ == "__main__":
    code = main()
    if len(sys.argv) == 1:
        try:
            input("Press Enter to close.")
        except EOFError:
            pass
    sys.exit(code)
