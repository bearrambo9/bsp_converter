"""Dev helper: turn one child folder of a converted package (e.g. Triggers) into Luau that rebuilds it inside an
installed map, so a converter fix to triggers / entities can be applied without re-importing the whole package.
    python folder_patch.py output/<map>/<map>_package.rbxmx Triggers > patch.lua
Only Parts with Anchored/CanCollide/CanQuery/Transparency/CFrame/Size and attributes are supported (what
mapfolder.part() writes)."""
import base64
import struct
import sys
import xml.etree.ElementTree as ET


def decode_attrs(b64):
    data = base64.b64decode(b64)
    n = struct.unpack_from("<I", data, 0)[0]
    o, out = 4, {}
    for _ in range(n):
        kl = struct.unpack_from("<I", data, o)[0]; o += 4
        k = data[o:o + kl].decode(); o += kl
        t = data[o]; o += 1
        if t == 3:
            v = data[o] == 1; o += 1
        elif t == 6:
            v = struct.unpack_from("<d", data, o)[0]; o += 8
        elif t == 0x11:
            v = struct.unpack_from("<fff", data, o); o += 12
        elif t == 2:
            sl = struct.unpack_from("<I", data, o)[0]; o += 4
            v = data[o:o + sl].decode(); o += sl
        else:
            raise ValueError(f"attribute type {t}")
        out[k] = v
    return out


def lua_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, tuple):
        return "Vector3.new(%s)" % ",".join(repr(float(x)) for x in v)
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def part_rows(item):
    props = item.find("Properties")
    name = props.find("string[@name='Name']").text
    get = lambda tag, key: props.find(f"{tag}[@name='{key}']")
    cf = get("CoordinateFrame", "CFrame")
    c = [float(cf.find(k).text) for k in ["X", "Y", "Z", "R00", "R01", "R02", "R10", "R11", "R12", "R20", "R21", "R22"]]
    s = get("Vector3", "size")
    size = [float(s.find(k).text) for k in "XYZ"]
    a = get("BinaryString", "AttributesSerialize")
    attrs = decode_attrs(a.text) if a is not None and a.text else {}
    flags = [get("bool", k).text == "true" for k in ("CanCollide", "CanQuery")]
    tr = float(get("float", "Transparency").text)
    at = ",".join(f"[{lua_value(k)}]={lua_value(v)}" for k, v in attrs.items())
    return "{%s,{%s},{%s},%s,%s,%s,{%s}}" % (lua_value(name), ",".join(map(repr, c)), ",".join(map(repr, size)),
                                            str(flags[0]).lower(), str(flags[1]).lower(), tr, at)


def main():
    path, folder_name = sys.argv[1], sys.argv[2]
    root = ET.parse(path).getroot()
    model = root.find("Item")
    target = None
    for child in model.findall("Item"):
        if child.find("Properties/string[@name='Name']").text == folder_name:
            target = child
    rows = [part_rows(i) for i in target.iter("Item") if i.get("class") == "Part"]
    print("return {" + ",\n".join(rows) + "}")


if __name__ == "__main__":
    main()
