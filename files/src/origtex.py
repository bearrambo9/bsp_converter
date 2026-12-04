"""Original textures (convert.py --original-textures): each BSP material keeps its OWN texture instead of a CC0
library replacement.

    OriginalTextures(bsp, cache_dir, fallback)   fallback: the texlib.Library (or None) for materials whose texture
                                                 the map does not carry
    .pick(info) -> entry | None                  same contract as texlib.Library.pick
    .pixels(entry, size) -> RGBA bytes           same contract as texlib.Library.pixels

Where a texture comes from: the material's VMT in the map's embedded pakfile -> its $basetexture -> that VTF in the
pakfile (decoded with props.decode_vtf, largest mip). "patch" VMTs (cubemap / water variants) follow their "include"
and apply "replace" / "insert" keys. Stock game materials that the pakfile lacks fall back to the library, as before,
and so does water (Source's water is a shader, not a plain texture: the shared library water keeps working).

Decoded textures are cached as PNG files in <cache_dir> (one per material), so a re-run is quick and they can be
inspected. UVs need no change: the converter already maps faces with the texinfo vectors / the texture's own
dimensions (texdata width / height), which is exactly what the original texture was authored for.

Note: these are the map's (and its author's) own images. Shipping them in a public game is the map author's /
rights holder's call, which is why the library replacement stays the default."""
import os
import re

import numpy as np

import props as _props

SKIP_CLASSES = {"skip"}
FALLBACK_CLASSES = {"water"}  # keep the shared library water


def _keys(text):
    """VMT keys of the top block and of "replace" / "insert" blocks: { key: value } (lowercased keys)."""
    out = {}
    for k, v in re.findall(r'"?(\$[\w]+|include)"?\s+"([^"]*)"', text, re.I):
        out[k.lower()] = v.strip()
    if "include" not in out:
        m = re.search(r'"?include"?\s+([^\s"{}]+)', text, re.I)
        if m:
            out["include"] = m.group(1)
    return out


class OriginalTextures:
    def __init__(self, bsp, cache_dir, fallback=None):
        self.fallback = fallback
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        pak = bsp.pakfile()
        self.pak = pak
        self.names = {n.lower().replace("\\", "/"): n for n in pak.namelist()} if pak else {}
        self.cache = {}
        self.stats = {"original": 0, "fallback": 0, "missing": []}

    def _read(self, path):
        n = self.names.get(path.lower().replace("\\", "/"))
        return self.pak.read(n) if n else None

    def _basetexture(self, material):
        """The $basetexture of a material, following patch includes (depth-limited), or None."""
        path = "materials/" + material + ".vmt"
        if path.lower() not in self.names:
            # only the cubemap-patched copy is packed: materials/maps/<map>/<material>_x_y_z.vmt
            tail = "/" + material.lower() + "_"
            for n in self.names:
                if n.startswith("materials/maps/") and tail in n and n.endswith(".vmt"):
                    path = n
                    break
        replaced = {}
        for _ in range(4):
            raw = self._read(path)
            if raw is None:
                return replaced.get("$basetexture")
            keys = _keys(raw.decode("latin1", "replace"))
            # a patch's replace / insert keys win over the included material's
            for k, v in keys.items():
                if k != "include" and k not in replaced:
                    replaced[k] = v
            inc = keys.get("include")
            if not inc:
                return replaced.get("$basetexture")
            inc = inc.replace("\\", "/").lower()
            path = inc if inc.startswith("materials/") else "materials/" + inc
            if not path.endswith(".vmt"):
                path += ".vmt"
        return replaced.get("$basetexture")

    def _original(self, info):
        name = info["name"]
        tex = self._basetexture(name)
        candidates = [tex] if tex else []
        candidates.append(name)  # a material named after its texture
        for t in candidates:
            t = t.replace("\\", "/").lower()
            if t.startswith("materials/"):
                t = t[len("materials/"):]
            if t.endswith(".vtf"):
                t = t[:-4]
            raw = self._read("materials/" + t + ".vtf")
            if raw is None:
                continue
            img = _props.decode_vtf(raw)
            if img is None:
                continue
            img = img.convert("RGBA")
            file = os.path.join(self.cache_dir, re.sub(r"[^\w.-]+", "__", name) + ".png")
            img.save(file)
            rgb = np.asarray(img, dtype=np.float64)[:, :, :3] / 255.0
            lin = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
            avg = [float(x) for x in lin.reshape(-1, 3).mean(axis=0)]
            return {"name": "orig/" + name, "file": os.path.abspath(file), "avg_linear": avg,
                    "category": info.get("category"), "original": True}
        return None

    def pick(self, info):
        if info["class"] in SKIP_CLASSES:
            return None
        key = info["name"]
        if key in self.cache:
            return self.cache[key]
        entry = None
        if info["class"] not in FALLBACK_CLASSES:
            entry = self._original(info)
        if entry is not None:
            self.stats["original"] += 1
        else:
            entry = self.fallback.pick(info) if self.fallback else None
            self.stats["fallback"] += 1
            if info["class"] not in FALLBACK_CLASSES:
                self.stats["missing"].append(key)
        self.cache[key] = entry
        return entry

    def pixels(self, entry, size):
        from PIL import Image
        if entry.get("original"):
            img = Image.open(entry["file"]).convert("RGBA")
            if img.size != (size, size):
                img = img.resize((size, size), Image.LANCZOS)
            return img.tobytes()
        return self.fallback.pixels(entry, size)
