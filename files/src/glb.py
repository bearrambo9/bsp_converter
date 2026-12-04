"""Minimal glTF 2.0 binary (.glb) writer for baked map meshes: one node + mesh per batch, with POSITION, NORMAL,
TEXCOORD_0, COLOR_0 (baked BSP lighting) and u32 indices. Units are studs; Roblox imports metres... the converter
writes positions already in studs and the import keeps the scale (checked against the batch sizes after import).

    write(path, meshes)   meshes = [{name, positions (N,3 f32), normals (N,3 f32), uvs (N,2 f32), colors (N,4 u8),
                                     indices (M,3 u32), image (optional PNG bytes)}]
"""
import json
import struct

import numpy as np


def write(path, meshes):
    bin_chunks = []
    offset = 0
    buffer_views, accessors, gl_meshes, nodes, images, textures, materials, samplers = [], [], [], [], [], [], [], []
    image_index = {}

    def add_view(data, target=None):
        nonlocal offset
        pad = (-len(data)) % 4
        bv = {"buffer": 0, "byteOffset": offset, "byteLength": len(data)}
        if target:
            bv["target"] = target
        buffer_views.append(bv)
        bin_chunks.append(data + b"\0" * pad)
        offset += len(data) + pad
        return len(buffer_views) - 1

    def add_accessor(arr, ctype, typ, target, normalized=False, minmax=False):
        view = add_view(np.ascontiguousarray(arr).tobytes(), target)
        acc = {"bufferView": view, "componentType": ctype, "count": int(arr.shape[0]), "type": typ}
        if normalized:
            acc["normalized"] = True
        if minmax:
            acc["min"] = [float(x) for x in arr.min(axis=0)]
            acc["max"] = [float(x) for x in arr.max(axis=0)]
        accessors.append(acc)
        return len(accessors) - 1

    for m in meshes:
        P = np.asarray(m["positions"], "<f4")
        attrs = {"POSITION": add_accessor(P, 5126, "VEC3", 34962, minmax=True)}
        if m.get("normals") is not None:
            attrs["NORMAL"] = add_accessor(np.asarray(m["normals"], "<f4"), 5126, "VEC3", 34962)
        if m.get("uvs") is not None:
            attrs["TEXCOORD_0"] = add_accessor(np.asarray(m["uvs"], "<f4"), 5126, "VEC2", 34962)
        if m.get("colors") is not None:
            attrs["COLOR_0"] = add_accessor(np.asarray(m["colors"], "u1"), 5121, "VEC4", 34962, normalized=True)
        idx = add_accessor(np.asarray(m["indices"], "<u4").reshape(-1), 5125, "SCALAR", 34963)
        prim = {"attributes": attrs, "indices": idx, "mode": 4}
        img = m.get("image")
        if img is not None:
            key = m.get("image_key", id(img))
            if key not in image_index:
                v = add_view(img)
                images.append({"bufferView": v, "mimeType": "image/png", "name": str(key)})
                textures.append({"source": len(images) - 1, "sampler": 0})
                materials.append({"name": str(key), "pbrMetallicRoughness": {"baseColorTexture": {"index": len(textures) - 1},
                                                                             "metallicFactor": 0.0, "roughnessFactor": 1.0}})
                image_index[key] = len(materials) - 1
            prim["material"] = image_index[key]
        gl_meshes.append({"name": m["name"], "primitives": [prim]})
        node = {"name": m["name"], "mesh": len(gl_meshes) - 1}
        if m.get("translation") is not None:
            node["translation"] = [float(x) for x in m["translation"]]
        nodes.append(node)

    gltf = {"asset": {"version": "2.0", "generator": "tools/bsp_converter"}, "scene": 0,
            "scenes": [{"nodes": list(range(len(nodes)))}], "nodes": nodes, "meshes": gl_meshes,
            "buffers": [{"byteLength": offset}], "bufferViews": buffer_views, "accessors": accessors}
    if images:
        samplers.append({"wrapS": 10497, "wrapT": 10497})
        gltf.update({"images": images, "textures": textures, "materials": materials, "samplers": samplers})
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * ((-len(js)) % 4)
    binary = b"".join(bin_chunks)
    total = 12 + 8 + len(js) + 8 + len(binary)
    with open(path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total))
        f.write(struct.pack("<II", len(js), 0x4E4F534A) + js)
        f.write(struct.pack("<II", len(binary), 0x004E4942) + binary)
    return total
