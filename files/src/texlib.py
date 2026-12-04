"""Material library (assets/materials, CC0) -> replacement textures for BSP materials.

    Library.load(root)                     reads <root>/library.json (unpacks materials_library.zip first if needed)
    lib.pick(info) -> entry | None         the replacement for a BSP material (Materials.info dict), or None = keep
                                           the material's own flat colour (glass, water, unknown categories)
    lib.pixels(entry, size) -> RGBA bytes  the texture, resized for the package

Choice: the converter category (from the material name / $surfaceprop) gives a pool of library folders; inside the
pool the texture whose average colour is nearest the BSP material's reflectivity (hue first, then brightness) wins, so
a reddish brick gets a reddish wall, a dark metal a dark metal. Deterministic: the same material always gets the same
texture. The colour difference left over is corrected per material by a tint (vertex colour)."""
import json
import os
import zipfile

import numpy as np

POOLS = {
    "button": ["button"],
    "concrete": ["concrete", "floor"],
    "plaster": ["concrete", "wall"],
    "brick": ["wall"],
    "stone": ["stone", "wall"],
    "tile": ["tile", "floor"],
    "metal": ["metal", "rust"],
    "wood": ["wood"],
    "dirt": ["ground"],
    "sand": ["ground"],
    "grass": ["grass"],
    "gravel": ["gravel"],
}
NO_REPLACE_CLASSES = {"glass", "translucent", "skip"}
# Water (material class "water": SURF_WARP / the water shader / "water" in the name) gets a real water texture from the
# library's Elements folder instead of its flat reflectivity colour: water materials are often missing from the BSP's
# pak, and the compiler's reflectivity for a missing texture is the purple checkerboard's average, which is why water
# rendered purple (2026-11-30). Clear blue / green-blue water, chosen by hue when the reflectivity is believable.
WATER_TEXTURES = ["P3_Elements_07", "P3_Elements_01", "P3_Elements_02", "P3_Elements_06", "P3_Elements_08",
                  "P3_Elements_11", "P3_Elements_12"]
WATER_DEFAULT = "P3_Elements_07"


def implausible_water(refl):
    """True for a reflectivity no real water has: purple / magenta (missing-texture checkerboard) or grey-red."""
    r, g, b = (float(x) for x in refl)
    return (r > g * 1.15 and b > g * 1.15) or r > b * 1.2


class Library:
    def __init__(self, root, entries):
        self.root = root
        self.entries = entries
        self.by_cat = {}
        for e in entries:
            self.by_cat.setdefault(e["category"], []).append(e)
        self.cache = {}

    @staticmethod
    def load(root):
        manifest = os.path.join(root, "library.json")
        parts = sorted(f for f in os.listdir(root) if f.startswith("materials_part_") and f.endswith(".zip")) \
            if os.path.isdir(root) else []
        if parts and not os.path.isdir(os.path.join(root, "concrete")):
            print("Unpacking the material library (first run) ...")
            for p in parts:
                with zipfile.ZipFile(os.path.join(root, p)) as z:
                    z.extractall(root)
        if not os.path.isfile(manifest):
            return None
        data = json.load(open(manifest))
        entries = [e for e in data["textures"] if os.path.isfile(os.path.join(root, e["file"]))]
        return Library(root, entries) if entries else None

    def pick(self, info):
        if info["class"] == "water":
            return self.pick_water(info)
        if info["class"] in NO_REPLACE_CLASSES or not info.get("category"):
            return None
        key = info["name"]
        if key in self.cache:
            return self.cache[key]
        pool = [e for c in POOLS.get(info["category"], []) for e in self.by_cat.get(c, [])]
        if not pool:
            self.cache[key] = None
            return None
        refl = np.maximum(np.array(info["refl"], dtype=np.float64), 1e-4)
        rc = refl / refl.sum()
        best, best_d = None, 1e9
        for i, e in enumerate(pool):
            avg = np.maximum(np.array(e["avg_linear"], dtype=np.float64), 1e-4)
            ec = avg / avg.sum()
            d = float(np.sum((rc - ec) ** 2)) * 40 + abs(np.log(refl.mean() / avg.mean())) * 0.15 + i * 1e-7
            if d < best_d:
                best, best_d = e, d
        self.cache[key] = best
        return best

    def pick_water(self, info):
        """Every Source water surface uses the same library water texture (WATER_DEFAULT; the game's shared water image
        rbxassetid://112182969625149 is this texture)."""
        by_name = {e["name"]: e for e in self.entries}
        return by_name.get(WATER_DEFAULT)

    def pixels(self, entry, size):
        from PIL import Image
        img = Image.open(os.path.join(self.root, entry["file"])).convert("RGBA")
        if img.size != (size, size):
            img = img.resize((size, size), Image.LANCZOS)
        return img.tobytes()
