"""setup.bat runs this: checks the Python packages and the converter's own files load."""
import importlib, os, sys
os.chdir(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.getcwd())
bad = []
for m in ("numpy", "PIL", "scipy", "bspfile", "materials", "bspcollision", "mapfolder", "texlib", "props", "glb", "origtex", "water", "convert"):
    try:
        importlib.import_module(m)
    except Exception as e:  # noqa: BLE001
        bad.append(f"{m}: {e}")
import convert  # noqa: E402
lib = convert.LIBRARY_ROOT
if not os.path.isdir(lib):
    bad.append(f"texture library missing: {lib}")
if bad:
    print("Setup check FAILED:")
    for b in bad:
        print("  " + b)
    sys.exit(1)
print(f"Setup check OK (Python {sys.version.split()[0]}).")
