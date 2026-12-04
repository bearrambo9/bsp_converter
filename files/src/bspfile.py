"""Direct reader for Source engine BSP files (v19-v21, CS:GO / Source 2013 / Momentum).

Only the lumps the converter needs are decoded; every structure follows the public bspfile.h layout
(Valve Developer Community "BSP (Source)"). LZMA-compressed lumps (CS:GO) are decompressed transparently.
"""
import io
import lzma
import struct
import zipfile

import numpy as np

HEADER_LUMPS = 64

LUMP_ENTITIES = 0
LUMP_PLANES = 1
LUMP_TEXDATA = 2
LUMP_VERTEXES = 3
LUMP_TEXINFO = 6
LUMP_FACES = 7
LUMP_LIGHTING = 8
LUMP_EDGES = 12
LUMP_SURFEDGES = 13
LUMP_MODELS = 14
LUMP_DISPINFO = 26
LUMP_DISP_VERTS = 33
LUMP_GAME_LUMP = 35
LUMP_PAKFILE = 40
LUMP_TEXDATA_STRING_DATA = 43
LUMP_TEXDATA_STRING_TABLE = 44
LUMP_LIGHTING_HDR = 53
LUMP_FACES_HDR = 58

# texinfo flags (bspflags.h)
SURF_LIGHT = 0x1
SURF_SKY2D = 0x2
SURF_SKY = 0x4
SURF_WARP = 0x8
SURF_TRANS = 0x10
SURF_NODRAW = 0x80
SURF_HINT = 0x100
SURF_SKIP = 0x200
SURF_NOLIGHT = 0x400

FACE_DTYPE = np.dtype([
    ("planenum", "<u2"), ("side", "u1"), ("onnode", "u1"), ("firstedge", "<i4"), ("numedges", "<i2"),
    ("texinfo", "<i2"), ("dispinfo", "<i2"), ("fogvolume", "<i2"), ("styles", "u1", 4), ("lightofs", "<i4"),
    ("area", "<f4"), ("lmmins", "<i4", 2), ("lmsize", "<i4", 2), ("origface", "<i4"), ("numprims", "<u2"),
    ("firstprim", "<u2"), ("smoothing", "<u4"),
])
TEXINFO_DTYPE = np.dtype([("tex", "<f4", (2, 4)), ("lm", "<f4", (2, 4)), ("flags", "<i4"), ("texdata", "<i4")])
TEXDATA_DTYPE = np.dtype([("refl", "<f4", 3), ("name", "<i4"), ("w", "<i4"), ("h", "<i4"), ("vw", "<i4"), ("vh", "<i4")])
MODEL_DTYPE = np.dtype([("mins", "<f4", 3), ("maxs", "<f4", 3), ("origin", "<f4", 3), ("headnode", "<i4"),
                        ("firstface", "<i4"), ("numfaces", "<i4")])
PLANE_DTYPE = np.dtype([("normal", "<f4", 3), ("dist", "<f4"), ("type", "<i4")])


class BspFile:
    def __init__(self, path):
        with open(path, "rb") as f:
            self.data = f.read()
        ident, self.version = struct.unpack_from("<4si", self.data, 0)
        if ident != b"VBSP":
            raise ValueError(f"{path}: not a Source BSP (ident {ident!r})")
        self.lumps = [struct.unpack_from("<iiii", self.data, 8 + i * 16) for i in range(HEADER_LUMPS)]
        self.path = path
        self._load()

    def lump(self, index):
        ofs, length, _version, uncompressed = self.lumps[index]
        raw = self.data[ofs:ofs + length]
        if uncompressed and raw[:4] == b"LZMA":
            # Valve's LZMA header: 'LZMA', actualSize, lzmaSize, properties[5]
            actual, _lz = struct.unpack_from("<ii", raw, 4)
            props = raw[12:17]
            dec = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA1,
                                                                    "dict_size": struct.unpack_from("<I", props, 1)[0],
                                                                    "lc": props[0] % 9, "lp": (props[0] // 9) % 5,
                                                                    "pb": props[0] // 45}])
            raw = dec.decompress(raw[17:], actual)
        return raw

    def _load(self):
        self.planes = np.frombuffer(self.lump(LUMP_PLANES), dtype=PLANE_DTYPE)
        self.vertices = np.frombuffer(self.lump(LUMP_VERTEXES), dtype="<f4").reshape(-1, 3)
        self.edges = np.frombuffer(self.lump(LUMP_EDGES), dtype="<u2").reshape(-1, 2)
        self.surfedges = np.frombuffer(self.lump(LUMP_SURFEDGES), dtype="<i4")
        self.texinfo = np.frombuffer(self.lump(LUMP_TEXINFO), dtype=TEXINFO_DTYPE)
        self.texdata = np.frombuffer(self.lump(LUMP_TEXDATA), dtype=TEXDATA_DTYPE)
        self.models = np.frombuffer(self.lump(LUMP_MODELS), dtype=MODEL_DTYPE)
        table = np.frombuffer(self.lump(LUMP_TEXDATA_STRING_TABLE), dtype="<i4")
        sdata = self.lump(LUMP_TEXDATA_STRING_DATA)
        self.texnames = [sdata[o:sdata.index(b"\0", o)].decode("latin1") for o in table]
        # LDR lightmaps when the map has them (their scale matches Source's LDR lightmapped shaders); HDR otherwise
        ldr_light = self.lump(LUMP_LIGHTING)
        if ldr_light:
            self.lighting, self.lighting_kind = ldr_light, "LDR"
            faces = self.lump(LUMP_FACES)
        else:
            self.lighting, self.lighting_kind = self.lump(LUMP_LIGHTING_HDR), "HDR"
            faces = self.lump(LUMP_FACES_HDR) or self.lump(LUMP_FACES)
        self.faces = np.frombuffer(faces, dtype=FACE_DTYPE)

    def material_of_texinfo(self, ti):
        td = self.texinfo[ti]["texdata"]
        if td < 0:
            return ""
        return self.texnames[self.texdata[td]["name"]]

    def face_polygon(self, fi):
        f = self.faces[fi]
        se = self.surfedges[f["firstedge"]:f["firstedge"] + f["numedges"]]
        idx = np.where(se >= 0, self.edges[np.abs(se), 0], self.edges[np.abs(se), 1])
        return self.vertices[idx].astype(np.float64)

    def entities(self):
        txt = self.lump(LUMP_ENTITIES).decode("latin1", errors="replace")
        out, cur, key = [], None, None
        i, n = 0, len(txt)
        while i < n:
            c = txt[i]
            if c == "{":
                cur = {"_outputs": []}
            elif c == "}":
                if cur is not None:
                    out.append(cur)
                cur = None
            elif c == '"':
                j = txt.index('"', i + 1)
                s = txt[i + 1:j]
                i = j
                if key is None:
                    key = s
                else:
                    if cur is not None:
                        if key in cur and key != "_outputs":
                            cur["_outputs"].append((key, s))  # repeated keys are I/O outputs
                        elif "\x1b" in s or s.count(",") >= 4 and key.startswith("On"):
                            cur["_outputs"].append((key, s))
                        else:
                            cur[key] = s
                    key = None
            i += 1
        return out

    def pakfile(self):
        raw = self.lump(LUMP_PAKFILE)
        if not raw:
            return None
        try:
            return zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile:
            return None
