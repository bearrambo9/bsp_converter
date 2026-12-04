"""Minimal VPK v1/v2 directory reader (Valve pak format, documented on the Valve Developer Community wiki)."""
import struct
import sys


def read_index(path):
    data = open(path, "rb").read()
    sig, ver, tree_size = struct.unpack_from("<III", data, 0)
    assert sig == 0x55AA1234, hex(sig)
    off = 12 if ver == 1 else 28
    end = off + tree_size
    entries = {}

    def cstr(o):
        e = data.index(b"\0", o)
        return data[o:e].decode("latin1"), e + 1

    o = off
    while True:
        ext, o = cstr(o)
        if not ext:
            break
        while True:
            d, o = cstr(o)
            if not d:
                break
            while True:
                name, o = cstr(o)
                if not name:
                    break
                crc, preload, archive, aoff, alen, term = struct.unpack_from("<IHHIIH", data, o)
                o += 18
                pre = data[o:o + preload]
                o += preload
                full = (f"{d}/" if d != " " else "") + f"{name}.{ext}"
                entries[full.lower()] = (archive, aoff, alen, pre, end)
    return entries, data


if __name__ == "__main__":
    ents, _ = read_index(sys.argv[1])
    for q in sys.argv[2:]:
        for k, v in ents.items():
            if q in k:
                print(k, v[0], v[1], v[2], len(v[3]))
