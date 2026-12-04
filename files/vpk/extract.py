"""Extract files from a VPK set into a directory tree (only archives present in `arch_dir` are read)."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from vpkindex import read_index  # noqa: E402


def extract(dir_vpk, paths, out_dir, arch_dir=None):
    ents, data = read_index(dir_vpk)
    arch_dir = arch_dir or os.path.dirname(dir_vpk)
    base = os.path.basename(dir_vpk)[:-len("_dir.vpk")]
    done, missing, need = [], [], {}
    for p in paths:
        e = ents.get(p.lower())
        if not e:
            missing.append(p)
            continue
        archive, off, ln, pre, end = e
        if archive == 0x7FFF:
            blob = pre + data[end + off:end + off + ln]
        else:
            fn = os.path.join(arch_dir, f"{base}_{archive:03d}.vpk")
            if not os.path.exists(fn):
                need.setdefault(archive, []).append(p)
                continue
            with open(fn, "rb") as f:
                f.seek(off)
                blob = pre + f.read(ln)
        dst = os.path.join(out_dir, p.lower())
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        open(dst, "wb").write(blob)
        done.append(p)
    return done, missing, need
