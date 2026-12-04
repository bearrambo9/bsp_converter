"""Source models (static props + prop_* entities) packed in the BSP: visual triangles and collision hulls.

Models come from the map's pakfile, then from the shared stock game assets (GameContent: CS:GO models extracted from the
game's VPKs into tools/bsp_converter/assets/shared). Formats: MDL v44-49,
VVD v4, VTX v7 (dx90), PHY (IVP compact surfaces). Independent implementation of the documented formats.
"""
import io
import math
import os
import re
import struct

import numpy as np

INCH_PER_METRE = 39.3700787
PROP_ENTITIES = ("prop_dynamic", "prop_dynamic_override", "prop_physics", "prop_physics_multiplayer",
                 "prop_physics_override", "prop_static", "prop_door_rotating", "prop_dynamic_glow")


def angle_matrix(pitch, yaw, roll):
    sp, cp = math.sin(math.radians(pitch)), math.cos(math.radians(pitch))
    sy, cy = math.sin(math.radians(yaw)), math.cos(math.radians(yaw))
    sr, cr = math.sin(math.radians(roll)), math.cos(math.radians(roll))
    return np.array([[cp * cy, sr * sp * cy - cr * sy, cr * sp * cy + sr * sy],
                     [cp * sy, sr * sp * sy + cr * cy, cr * sp * sy - sr * cy],
                     [-sp, sr * cp, cr * cp]])


def _cstr(d, o):
    e = d.find(b"\0", o)
    return d[o:e].decode("latin1")


class Model:
    """meshes: list of (material path, positions Nx3, normals Nx3, uvs Nx2, tris Mx3); hulls: list of point arrays."""

    def __init__(self, pak, path):
        base = path.lower().replace("\\", "/")[:-4]
        names = {n.lower(): n for n in pak.namelist()}

        def read(ext):
            n = names.get(base + ext)
            return pak.read(n) if n else None

        mdl, vvd, vtx = read(".mdl"), read(".vvd"), read(".dx90.vtx") or read(".vtx")
        self.meshes, self.hulls, self.skins = [], [], [[0]]
        if not (mdl and vvd and vtx):
            raise ValueError("model files missing")
        phy = read(".phy")
        self._parse(mdl, vvd, vtx)
        if phy:
            try:
                self.hulls = parse_phy(phy)
            except Exception:
                self.hulls = []

    def _parse(self, mdl, vvd, vtx):
        version = struct.unpack_from("<i", mdl, 4)[0]
        ntex, otex, ncd, ocd, nref, nfam, oskin, nbp, obp = struct.unpack_from("<9i", mdl, 204)
        self.textures = [_cstr(mdl, otex + i * 64 + struct.unpack_from("<i", mdl, otex + i * 64)[0]) for i in range(ntex)]
        self.cdmaterials = [_cstr(mdl, struct.unpack_from("<i", mdl, ocd + i * 4)[0]) for i in range(ncd)]
        self.skins = [list(struct.unpack_from(f"<{nref}h", mdl, oskin + f * nref * 2)) for f in range(nfam)] or [[0]]
        # VVD
        nlods = struct.unpack_from("<i", vvd, 12)[0]
        nfix, ofix, overt = struct.unpack_from("<3i", vvd, 48)
        nv_lod0 = struct.unpack_from("<i", vvd, 16)[0]
        raw = np.frombuffer(vvd, dtype=np.dtype([("w", "V16"), ("p", "<f4", 3), ("n", "<f4", 3), ("uv", "<f4", 2)]),
                            count=(len(vvd) - overt) // 48, offset=overt)
        if nfix:
            order = []
            for i in range(nfix):
                lod, src, num = struct.unpack_from("<3i", vvd, ofix + i * 12)
                if lod >= 0:
                    order.extend(range(src, src + num))
            verts = raw[np.array(order, dtype=np.int64)]
        else:
            verts = raw[:nv_lod0]
        # VTX
        vtx_ver, _, _, _, _, _, vnlods, _, vnbp, vobp = struct.unpack_from("<iiHHiiiiii", vtx, 0)
        for bpi in range(nbp):
            bp = obp + bpi * 16
            nmodels, mbase, omodel = struct.unpack_from("<iii", mdl, bp + 4)
            vbp = vobp + bpi * 8
            vnm, vom = struct.unpack_from("<ii", vtx, vbp)
            for mi in range(min(nmodels, vnm)):
                if mi > 0:
                    break  # first (default) body group model only
                m = bp + omodel + mi * 148
                nmesh, omesh, nverts, vindex = struct.unpack_from("<iiii", mdl, m + 72)
                vbase = vindex // 48
                vm = vbp + vom + mi * 8
                vnl, vol = struct.unpack_from("<ii", vtx, vm)
                lod = vm + vol  # LOD 0
                vnmesh, vomesh = struct.unpack_from("<ii", vtx, lod)
                for k in range(min(nmesh, vnmesh)):
                    me = m + omesh + k * 116
                    mat, _, mnv, voff = struct.unpack_from("<iiii", mdl, me)
                    vme = lod + vomesh + k * 9
                    nsg, osg = struct.unpack_from("<ii", vtx, vme)
                    sg_size = 25 if version < 49 else 33
                    if nsg > 1:
                        a = struct.unpack_from("<i", vtx, vme + osg + 25)[0]
                        sg_size = 33 if version >= 49 and a < 1 << 20 else 25
                    P, N, U, T = [], [], [], []
                    for g in range(nsg):
                        sg = vme + osg + g * sg_size
                        nv, ov, ni, oi = struct.unpack_from("<iiii", vtx, sg)
                        sv = np.frombuffer(vtx, dtype=np.dtype([("b", "V4"), ("id", "<u2"), ("bi", "V3")]), count=nv, offset=sg + ov)
                        idx = np.frombuffer(vtx, dtype="<u2", count=ni, offset=sg + oi).astype(np.int64)
                        gv = verts[vbase + voff + sv["id"].astype(np.int64)]
                        base = sum(len(x) for x in P)
                        P.append(gv["p"]); N.append(gv["n"]); U.append(gv["uv"])
                        T.append(idx[: len(idx) // 3 * 3].reshape(-1, 3) + base)
                    if T:
                        self.meshes.append((mat, np.concatenate(P).astype(np.float64), np.concatenate(N).astype(np.float64),
                                            np.concatenate(U).astype(np.float64), np.concatenate(T)))

    def material_path(self, pak_vmts, mat_index, skin=0):
        fam = self.skins[skin] if skin < len(self.skins) else self.skins[0]
        ti = fam[mat_index] if mat_index < len(fam) else mat_index
        tex = self.textures[ti].lower().replace("\\", "/") if ti < len(self.textures) else ""
        for cd in self.cdmaterials:
            p = (cd.lower().replace("\\", "/").strip("/") + "/" + tex).strip("/")
            if p in pak_vmts:
                return p
        return ((self.cdmaterials[0].lower().replace("\\", "/").strip("/") + "/") if self.cdmaterials else "") + tex


def parse_phy(phy):
    """-> list of convex hull point arrays (model space, inches)."""
    hdr, _, nsolids, _ = struct.unpack_from("<4i", phy, 0)
    o = hdr
    hulls = []
    for _ in range(nsolids):
        size = struct.unpack_from("<i", phy, o)[0]
        s = o + 4
        if phy[s:s + 4] == b"VPHY":
            surf = s + 28
        else:
            surf = s  # legacy: IVP surface directly
        root = struct.unpack_from("<i", phy, surf + 32)[0]
        led = surf + 48
        end = surf + root
        while led < end:
            pofs, _, flags = struct.unpack_from("<iii", phy, led)
            ntri = struct.unpack_from("<h", phy, led + 12)[0]
            if ntri <= 0:
                break
            end = min(end, led + pofs)  # the shared point block follows the last ledge
            step = 16 + ntri * 16
            if flags & 3:  # an inner ledge-tree hull (has children): its leaves are exported instead
                led += step
                continue
            idx = set()
            for t in range(ntri):
                tb = led + 16 + t * 16
                for e in range(3):
                    idx.add(struct.unpack_from("<I", phy, tb + 4 + e * 4)[0] & 0xFFFF)
            if idx:
                pts = np.array([struct.unpack_from("<3f", phy, led + pofs + i * 16) for i in sorted(idx)], dtype=np.float64)
                hulls.append(np.stack([pts[:, 0], pts[:, 2], -pts[:, 1]], axis=1) * INCH_PER_METRE)
            led += step
        o = s + size
    return hulls


class Hull(list):
    """(normal, dist) planes of one convex solid, with .bounds = (mins, maxs) of its points."""
    bounds = None


def hull_planes(points):
    """Convex hull -> Hull of (normal, dist) Source planes (outward, merged coplanar) or None."""
    from scipy.spatial import ConvexHull
    try:
        h = ConvexHull(points)
    except Exception:
        return None
    out = Hull()
    out.bounds = (points.min(axis=0), points.max(axis=0))
    for eq in h.equations:
        n, d = eq[:3], -eq[3]
        if not any(np.dot(n, m) > 0.9999 and abs(d - e) < 0.01 for m, e in out):
            out.append((n, d))
    # Edge bevels, as vbsp adds them to every brush: a box swept against a convex solid needs a plane along each edge
    # crossed with each axis, else the box-expanded solid sticks out past sharp edges (an invisible wall in mid-air
    # above a surf ramp's ridge). Kept when every vertex of the solid is behind the plane.
    verts = points[h.vertices]
    edges = set()
    for simplex in h.simplices:
        for a in range(3):
            i, j = sorted((int(simplex[a]), int(simplex[(a + 1) % 3])))
            edges.add((i, j))
    for i, j in edges:
        e = points[j] - points[i]
        le = np.linalg.norm(e)
        if le < 1e-3:
            continue
        e = e / le
        for k in range(3):
            for sgn in (1.0, -1.0):
                axis = np.zeros(3)
                axis[k] = sgn
                n = np.cross(e, axis)
                ln = np.linalg.norm(n)
                if ln < 1e-3:
                    continue
                n = n / ln
                d = float(np.dot(n, points[i]))
                if np.max(verts @ n - d) > 0.01:
                    continue
                if any(np.dot(n, m) > 0.9999 and abs(d - dd) < 0.01 for m, dd in out):
                    continue
                out.append((n, d))
    return out


def static_props(bsp):
    """-> list of dicts {model, origin, angles, skin, solid, scale} from the sprp game lump."""
    d = bsp.lump(35)
    if not d:
        return []
    n = struct.unpack_from("<i", d, 0)[0]
    data = open(bsp.path, "rb").read()
    for i in range(n):
        gid, _, ver, off, ln = struct.unpack_from("<4sHHii", d, 4 + i * 16)
        if gid[::-1] != b"sprp":
            continue
        raw = data[off:off + ln]
        nd = struct.unpack_from("<i", raw, 0)[0]
        names = [raw[4 + k * 128:4 + (k + 1) * 128].split(b"\0")[0].decode("latin1") for k in range(nd)]
        o = 4 + nd * 128
        nl = struct.unpack_from("<i", raw, o)[0]
        o += 4 + nl * 2
        np_ = struct.unpack_from("<i", raw, o)[0]
        o += 4
        if np_ <= 0:
            return []
        size = (len(raw) - o) // np_
        out = []
        for k in range(np_):
            b = o + k * size
            org = struct.unpack_from("<3f", raw, b)
            ang = struct.unpack_from("<3f", raw, b + 12)
            mi = struct.unpack_from("<H", raw, b + 24)[0]
            solid = raw[b + 30]
            skin = struct.unpack_from("<i", raw, b + 32)[0]
            scale = struct.unpack_from("<f", raw, b + size - 4)[0] if ver >= 11 else 1.0
            if not (0.01 < scale < 100):
                scale = 1.0
            out.append({"model": names[mi] if mi < nd else "", "origin": np.array(org), "angles": ang, "skin": skin,
                        "solid": solid, "scale": scale, "entity": None})
        return out
    return []


def entity_props(ents):
    out = []
    for e in ents:
        if e.get("classname", "") in PROP_ENTITIES and e.get("model", "").lower().endswith(".mdl"):
            org = np.array([float(x) for x in e.get("origin", "0 0 0").split()[:3]])
            ang = [float(x) for x in e.get("angles", "0 0 0").split()[:3]]
            out.append({"model": e["model"], "origin": org, "angles": ang, "skin": int(float(e.get("skin", 0) or 0)),
                        "solid": int(float(e.get("solid", 6) or 6)), "scale": float(e.get("modelscale", 1) or 1),
                        "entity": e})
    return out


def decode_vtf(raw):
    """VTF (DXT1/DXT5/BGRA8888/BGR888/RGBA8888) -> PIL RGBA image of the largest mip, or None."""
    from PIL import Image
    if raw[:4] != b"VTF\0":
        return None
    hsize = struct.unpack_from("<I", raw, 12)[0]
    w, h = struct.unpack_from("<HH", raw, 16)
    fmt = struct.unpack_from("<i", raw, 52)[0]
    mips = raw[56]
    lfmt = struct.unpack_from("<i", raw, 57)[0]
    lw, lh = raw[61], raw[62]
    frames = struct.unpack_from("<H", raw, 24)[0] or 1
    bpp = {13: 0.5, 15: 1, 12: 4, 0: 4, 2: 3, 3: 3}  # DXT1, DXT5, BGRA8888, RGBA8888, RGB888, BGR888
    if fmt not in bpp:
        return None

    def size_of(f, ww, hh):
        if f == 13:
            return max(1, (ww + 3) // 4) * max(1, (hh + 3) // 4) * 8
        if f == 15:
            return max(1, (ww + 3) // 4) * max(1, (hh + 3) // 4) * 16
        return ww * hh * int(bpp.get(f, 4))
    ver = struct.unpack_from("<II", raw, 4)
    o = hsize
    if ver[1] < 3 and lfmt >= 0 and lw:
        o += size_of(lfmt, lw, lh)
    elif ver[1] >= 3:
        nres = struct.unpack_from("<I", raw, 68)[0]
        for r in range(nres):
            tag, rofs = struct.unpack_from("<4sI", raw, 80 + r * 8)
            if tag[:3] == b"\x30\0\0":
                o = rofs
                break
    for m in range(mips - 1, 0, -1):
        o += size_of(fmt, max(1, w >> m), max(1, h >> m)) * frames
    data = raw[o:o + size_of(fmt, w, h)]
    try:
        if fmt == 13:
            return Image.frombytes("RGBA", (w, h), data, "bcn", 1)
        if fmt == 15:
            return Image.frombytes("RGBA", (w, h), data, "bcn", 3)
        if fmt == 12:
            b, g, r, a = Image.frombytes("RGBA", (w, h), data).split()
            return Image.merge("RGBA", (r, g, b, a))
        if fmt == 0:
            return Image.frombytes("RGBA", (w, h), data)
        if fmt == 2:
            return Image.frombytes("RGB", (w, h), data).convert("RGBA")
        if fmt == 3:
            b, g, r = Image.frombytes("RGB", (w, h), data).split()
            return Image.merge("RGB", (r, g, b)).convert("RGBA")
    except Exception:
        return None
    return None


def collect(bsp, ents, out_dir):
    """-> (props, report). Each prop: {"entity", "material", "texfile", "avg", "tris": [(P3x3 world, N3x3, UV3x2)], ...}
    as visual pieces, plus "hulls": list of world-space point arrays for collision."""
    pak = GameContent(bsp.pakfile())  # map pakfile + shared stock game assets
    report = {"static": 0, "entity": 0, "converted": 0, "missing_models": {}, "hulls": 0,
              "shared_assets": len(pak.local)}
    names = {n.lower(): n for n in pak.namelist()}
    vmts = {n[len("materials/"):-4] for n in names if n.startswith("materials/") and n.endswith(".vmt")}
    items = static_props(bsp)
    report["static"] = len(items)
    ep = entity_props(ents)
    report["entity"] = len(ep)
    items += ep
    models, textures = {}, {}
    pieces, hulls = [], []
    tex_dir = os.path.join(out_dir, "prop_textures")
    for it in items:
        path = it["model"].lower().replace("\\", "/")
        if path not in models:
            try:
                models[path] = Model(pak, path) if path in names else None
            except Exception as ex:  # noqa: BLE001
                models[path] = None
                report.setdefault("errors", {})[path] = str(ex)[:120]
        mdl = models[path]
        if mdl is None:
            report["missing_models"][path] = report["missing_models"].get(path, 0) + 1
            continue
        report["converted"] += 1
        R = angle_matrix(*it["angles"]) * it["scale"]
        org = it["origin"]
        for mat_i, P, N, U, T in mdl.meshes:
            mpath = mdl.material_path(vmts, mat_i, it["skin"])
            if mpath not in textures:
                textures[mpath] = _texture(pak, names, mpath, tex_dir)
            wp = P @ R.T + org
            wn = N @ (R / max(it["scale"], 1e-6)).T
            pieces.append({"entity": it["entity"], "material": mpath, "tex": textures[mpath], "P": wp, "N": wn, "UV": U,
                           "T": T, "model": path})
        if it["solid"] != 0:
            for hpts in mdl.hulls:
                hulls.append(hpts @ R.T + org)
    report["hulls"] = len(hulls)
    report["models"] = sorted(p for p, m in models.items() if m is not None)
    return pieces, hulls, report


def _texture(pak, names, mpath, tex_dir):
    from PIL import Image
    """material path -> {"file": png path, "avg_linear": [r,g,b], "translucent": bool} or None."""
    vmt_n = names.get("materials/" + mpath + ".vmt")
    if not vmt_n:
        return None
    text = pak.read(vmt_n).decode("latin1", "replace")
    m = re.search(r'"?\$basetexture"?\s+"?([^"\n\r]+)"?', text, re.I)
    if not m:
        return None
    vtf_n = names.get("materials/" + m.group(1).strip().lower().replace("\\", "/") + ".vtf")
    if not vtf_n:
        return None
    img = decode_vtf(pak.read(vtf_n))
    if img is None:
        return None
    os.makedirs(tex_dir, exist_ok=True)
    f = os.path.join(tex_dir, re.sub(r"[^\w]+", "_", mpath) + ".png")
    if max(img.size) > 512:  # same scale as the library textures (keeps the baked files small)
        k = 512 / max(img.size)
        img = img.resize((max(1, int(img.size[0] * k)), max(1, int(img.size[1] * k))), Image.LANCZOS)
    img.save(f)
    a = np.asarray(img.convert("RGB").resize((16, 16)), dtype=np.float64) / 255.0
    lin = np.where(a <= 0.04045, a / 12.92, ((a + 0.055) / 1.055) ** 2.4).reshape(-1, 3).mean(axis=0)
    return {"file": f, "avg_linear": [float(x) for x in lin],
            "translucent": bool(re.search(r'\$(translucent|alphatest)"?\s+"?1', text, re.I))}


SHARED_ASSETS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "shared")


class GameContent:
    """The map's pakfile first, then the shared game assets (tools/bsp_converter/assets/shared: stock CS:GO models and
    their materials extracted from the game's VPKs, laid out by their game paths, e.g. models/props_equipment/
    metalladder002.mdl). Source itself resolves a model the same way: map pakfile, then the game's VPKs. Read like a
    zip (namelist / read), so Model and _texture work on either."""

    def __init__(self, pak, shared=SHARED_ASSETS):
        self.pak = pak
        self.local = {}
        if os.path.isdir(shared):
            for root, _, files in os.walk(shared):
                for f in files:
                    full = os.path.join(root, f)
                    self.local[os.path.relpath(full, shared).replace(os.sep, "/").lower()] = full
        # also a zip of the same tree (assets/shared.zip): one file to copy between machines
        self.zip, self.zip_names = None, {}
        if os.path.isfile(shared + ".zip"):
            import zipfile
            self.zip = zipfile.ZipFile(shared + ".zip")
            self.zip_names = {n.lower(): n for n in self.zip.namelist() if not n.endswith("/")}
            for k in self.zip_names:
                self.local.setdefault(k, None)
        self.pak_names = {n.lower(): n for n in pak.namelist()} if pak is not None else {}

    def namelist(self):
        return list(self.pak_names.values()) + [k for k in self.local if k not in self.pak_names]

    def read(self, name):
        key = name.lower()
        if key in self.pak_names:
            return self.pak.read(self.pak_names[key])
        if self.local.get(key) is None:
            return self.zip.read(self.zip_names[key])
        with open(self.local[key], "rb") as f:
            return f.read()

    def has(self, name):
        key = name.lower()
        return key in self.pak_names or key in self.local


def missing_placements(bsp, ents):
    """Props whose model is NOT in the map's pakfile (stock game models): [{m, cf (12 numbers, Roblox CFrame), solid}].
    Written to the package as MissingProps; the game fills them from ServerStorage.PropLibrary (models copied from older
    imports) when the map loads, so e.g. CS:GO's stock ladder models still show. Weapon models are skipped (the game
    has its own weapon pickups)."""
    content = GameContent(bsp.pakfile())
    out = []
    P = np.array([[-1.0, 0, 0], [0, 0, 1.0], [0, 1.0, 0]])  # Source (x, y, z) -> Roblox (-x, z, y)
    for it in static_props(bsp) + entity_props(ents):
        path = it["model"].lower().replace("\\", "/")
        if not path or content.has(path) or path.startswith("models/weapons/"):
            continue
        R = P @ angle_matrix(*it["angles"]) @ P.T
        o = P @ np.asarray(it["origin"], dtype=np.float64) / 16.0
        cf = [round(float(v), 5) for v in (*o, *R.reshape(-1))]
        out.append({"m": path, "cf": cf, "solid": int(it.get("solid") or 0)})
    return out
