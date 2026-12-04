"""Material classification: how each original Source material should render, independent of its texture.

The original textures are never exported (Valve / map-author assets). What is kept per material:
  * render class   opaque | alphatest | translucent | glass | water | skip (tools, sky, nodraw)
  * base colour    texdata reflectivity (the compiler's average colour of the texture, linear) - a single
                   colour, not the texture - used as the flat albedo that the baked lightmap multiplies
  * category       concrete / metal / wood / ... from the name and $surfaceprop (footsteps, replacement textures)
VMT keys come from the map's embedded pakfile when it has the material; otherwise from the name alone.
"""
import re

SKIP_PREFIXES = ("tools/toolsnodraw", "tools/toolsskybox", "tools/toolsclip", "tools/toolsplayerclip",
                 "tools/toolsinvisible", "tools/toolstrigger", "tools/toolshint", "tools/toolsskip",
                 "tools/toolsnpcclip", "tools/toolsareaportal", "tools/toolsoccluder", "tools/toolsfog",
                 "tools/toolsblock_los", "tools/toolsskyfog", "tools/toolsdotted", "tools/toolsgrenadeclip",
                 "tools/toolsinvisibleladder", "tools/toolsblocklight", "tools/toolsblockbullets",
                 "tools/toolsmonsterclip", "tools/toolsbrushclip")

CATEGORIES = [
    ("button", r"button|btn|switch"),  # func_button faces and button-named materials (library: button_default)
    ("glass", r"glass|window"),
    ("water", r"water|liquid"),
    ("metal", r"metal|steel|iron|grate|chainlink|fence|pipe|vent|rust"),
    ("wood", r"wood|plank|crate"),
    ("brick", r"brick"),
    ("tile", r"tile"),
    ("stone", r"stone|rock|cliff|marble|cobble"),
    ("sand", r"sand|desert"),
    ("dirt", r"dirt|mud|ground"),
    ("grass", r"grass|foliage|leaf"),
    ("gravel", r"gravel"),
    ("plaster", r"plaster|wall"),
    ("concrete", r"concrete|cement|asphalt|road"),
]


def _vmt_keys(text):
    keys = {}
    for k, v in re.findall(r'"?(\$[\w]+|%[\w]+)"?\s+"?([^"\n\r]*)"?', text):
        keys[k.lower()] = v.strip().lower()
    shader = re.match(r'\s*"?([\w]+)"?', text)
    keys["_shader"] = shader.group(1).lower() if shader else ""
    return keys


class Materials:
    def __init__(self, bsp):
        self.bsp = bsp
        self.vmts = {}
        pak = bsp.pakfile()
        if pak:
            for n in pak.namelist():
                ln = n.lower()
                if ln.startswith("materials/") and ln.endswith(".vmt"):
                    try:
                        self.vmts[ln[len("materials/"):-4]] = _vmt_keys(pak.read(n).decode("latin1", "replace"))
                    except Exception:
                        pass
        self.cache = {}

    def info(self, texinfo_index):
        if texinfo_index in self.cache:
            return self.cache[texinfo_index]
        bsp = self.bsp
        ti = bsp.texinfo[texinfo_index]
        flags = int(ti["flags"])
        name = bsp.material_of_texinfo(texinfo_index).lower().replace("\\", "/")
        td = bsp.texdata[ti["texdata"]] if ti["texdata"] >= 0 else None
        refl = tuple(float(x) for x in td["refl"]) if td is not None else (0.5, 0.5, 0.5)
        vmt = self.vmts.get(name) or self.vmts.get(re.sub(r"_-?\d+_-?\d+_-?\d+$", "", name)) or {}
        # cubemap-patched names: maps/<map>/<material>_x_y_z -> the base material
        base = re.sub(r"^maps/[^/]+/", "", re.sub(r"_-?\d+_-?\d+_-?\d+$", "", name))
        cls = "opaque"
        if flags & (0x2 | 0x4 | 0x80 | 0x100 | 0x200) or base.startswith(SKIP_PREFIXES) or base.startswith("tools/toolsskybox"):
            cls = "skip"
        elif flags & 0x8 or vmt.get("_shader") == "water" or "water" in base and "waterfall" not in base:
            cls = "water"
        elif vmt.get("$translucent") == "1" or flags & 0x10:
            cls = "glass" if re.search(r"glass|window", base) else "translucent"
        elif vmt.get("$alphatest") == "1":
            cls = "alphatest"
        elif re.search(r"glass|window", base) and "frame" not in base:
            cls = "glass"
        surfprop = vmt.get("$surfaceprop", "")
        # category: from the material name, else from $surfaceprop; None = unknown (keeps its own flat colour)
        category = None
        for cat, pat in CATEGORIES:
            if re.search(pat, base):
                category = cat
                break
        if category is None and surfprop:
            for cat, pat in CATEGORIES:
                if re.search(pat, surfprop):
                    category = cat
                    break
            if category is None and re.search(r"tile|ceramic", surfprop):
                category = "tile"
        info = {"name": base, "class": cls, "refl": refl, "category": category, "surfaceprop": surfprop,
                "alpha": float(vmt.get("$alpha", "1") or 1) if re.match(r"^[\d.]+$", vmt.get("$alpha", "1") or "1") else 1.0,
                "selfillum": vmt.get("$selfillum") == "1", "flags": flags, "vmt": bool(vmt)}
        self.cache[texinfo_index] = info
        return info
