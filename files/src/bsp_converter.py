"""bsp_converter: converts a CS:GO / Source map for the Roblox Source engine. Run bsp_converter.bat (double-click,
or drag .bsp files onto it) and answer the questions:

  first run   asks to install the Python packages (numpy, Pillow, scipy), then offers to install the BspImporter
              plugin into Roblox Studio
  every run   the .bsp file location, the textures (1 original, 2 replacement, 3 none) and, optionally, an output
              directory (default: a folder named after the map in the current directory)
  then        converts and offers to import the map straight into Studio (BspImporter, auto importer enabled): it lands
              in ServerStorage.BspPackages.<map> and never overwrites an existing map (a duplicate gets _import)

Without the plugin: drag <output>/<map>/<map>_package.rbxmx into Studio > ServerStorage > BspPackages, never over an
existing map's package. Owner only: bsp_converter.bat --setup-publishing saves the Open Cloud key for mesh publishing.
convert.py (command line, all options) is unchanged; this file only drives it.
"""
import base64
import json
import os
import struct
import subprocess
import sys
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))  # src/
ROOT = os.path.dirname(HERE)  # tools/bsp_converter/files: the converter's own files (vpk, config.json, settings)
REPO = os.path.dirname(ROOT)  # tools/bsp_converter: the repo (bsp_converter.bat, VERSION, .git, output)
SETTINGS = os.path.join(ROOT, ".bsp_converter.json")
PLUGIN_SOURCE = os.path.join(HERE, "studio_plugin", "BspImporter.lua")
PLUGIN_FILE = "BspImporter.rbxmx"
PORT = 34873
IMPORT_WAIT = 90  # seconds to wait for Studio to pick the map up
CHUNK_BYTES = 1_500_000  # JSON per plugin request


def say(text=""):
    print(f"[bsp_converter] {text}" if text else "")


_input_closed = False


def ask(text):
    global _input_closed
    try:
        return input(f"[bsp_converter] {text}").strip()
    except EOFError:  # the window's input is gone (closed / piped): answer empty, and "no" to yes / no questions
        _input_closed = True
        return ""


def yes(text):
    while True:
        a = ask(f"{text} (y or n): ").lower()
        if a in ("y", "yes", "n", "no"):
            return a.startswith("y")
        if _input_closed:
            return False


def clear():
    os.system("cls" if os.name == "nt" else "clear")


def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings(s):
    try:
        with open(SETTINGS, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=1)
    except OSError:
        pass


# ---------------------------------------------------------------- first run: packages


def deps_ok():
    try:
        import numpy  # noqa: F401
        import PIL  # noqa: F401
        import scipy  # noqa: F401
        return True
    except ImportError:
        return False


def install_deps():
    say("installing numpy, Pillow, scipy ...")
    cmd = [sys.executable, "-m", "pip", "install", "--user", "-r", os.path.join(HERE, "requirements.txt")]
    r = subprocess.run(cmd)
    if r.returncode != 0:
        say("pip failed. Try running setup.bat, or: " + " ".join(cmd))
        return False
    import importlib
    importlib.invalidate_caches()
    import site
    try:  # a --user install made this run: put the user site on the path now
        user_site = site.getusersitepackages()
        if user_site not in sys.path:
            sys.path.append(user_site)
    except Exception:
        pass
    return deps_ok()


# ---------------------------------------------------------------- the Studio plugin


def plugins_dir():
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        return os.path.join(base, "Roblox", "Plugins") if base else None
    if sys.platform == "darwin":
        return os.path.expanduser("~/Documents/Roblox/Plugins")
    return None


def plugin_installed():
    d = plugins_dir()
    return bool(d) and os.path.isfile(os.path.join(d, PLUGIN_FILE))


def plugin_xml():
    with open(PLUGIN_SOURCE, encoding="utf-8") as f:
        src = f.read()
    src = src.replace("]]>", "]] >")  # never inside this file, but CDATA must not end early
    return ('<roblox version="4"><Item class="Script" referent="RBX0"><Properties>'
            '<string name="Name">BspImporter</string>'
            f'<ProtectedString name="Source"><![CDATA[{src}]]></ProtectedString>'
            '</Properties></Item></roblox>')


def refresh_plugin():
    """Every run: an INSTALLED BspImporter that differs from this version's (an update changed it) is replaced, so
    plugin fixes reach Studio too. Never installs it when the user has not; any error: left as it is."""
    d = plugins_dir()
    if not d or not plugin_installed():
        return
    path = os.path.join(d, PLUGIN_FILE)
    try:
        xml = plugin_xml()
        with open(path, encoding="utf-8") as f:
            if f.read() == xml:
                return
        with open(path, "w", encoding="utf-8") as f:
            f.write(xml)
    except OSError:
        return
    say("the BspImporter Studio plugin was updated. If Roblox Studio is open, restart it to load the new version.")


def install_plugin():
    d = plugins_dir()
    if not d:
        say("Studio's Plugins folder is only known on Windows and macOS: skipped.")
        return False
    xml = plugin_xml()
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, PLUGIN_FILE), "w", encoding="utf-8") as f:
        f.write(xml)
    say(f"BspImporter plugin installed: {os.path.join(d, PLUGIN_FILE)}")
    say("if Roblox Studio is open, restart it to load the plugin (toolbar \"BSP Converter\", button \"BSP Importer\").")
    return True


# ---------------------------------------------------------------- package (.rbxmx) -> plugin nodes


def decode_attributes(b64):
    raw = base64.b64decode(b64 or "")
    if len(raw) < 4:
        return {}
    out, pos = {}, 4
    (count,) = struct.unpack_from("<I", raw, 0)
    for _ in range(count):
        (kl,) = struct.unpack_from("<I", raw, pos)
        pos += 4
        key = raw[pos:pos + kl].decode("utf-8", "replace")
        pos += kl
        t = raw[pos]
        pos += 1
        if t == 2:
            (sl,) = struct.unpack_from("<I", raw, pos)
            pos += 4
            out[key] = raw[pos:pos + sl].decode("utf-8", "replace")
            pos += sl
        elif t == 3:
            out[key] = raw[pos] != 0
            pos += 1
        elif t == 6:
            (out[key],) = struct.unpack_from("<d", raw, pos)
            pos += 8
        elif t == 0x11:
            out[key] = list(struct.unpack_from("<fff", raw, pos))
            pos += 12
        else:
            raise ValueError(f"attribute {key!r}: type {t} is not supported by the importer")
    return out


def package_nodes(path):
    """Flattens <map>_package.rbxmx into nodes {i, parent, c, n, p, a}, parents first."""
    import xml.etree.ElementTree as ET
    root = ET.parse(path).getroot()
    nodes = []

    def walk(item, parent):
        node = {"i": len(nodes), "parent": parent, "c": item.get("class"), "n": "", "p": {}, "a": {}}
        nodes.append(node)
        props = item.find("Properties")
        for el in (props if props is not None else []):
            name, tag = el.get("name"), el.tag
            if name == "Name":
                node["n"] = el.text or ""
            elif name == "AttributesSerialize":
                node["a"] = decode_attributes(el.text)
            elif name == "Source":
                node["p"]["Source"] = el.text or ""
            elif tag == "CoordinateFrame":
                node["p"]["CFrame"] = [float(el.find(k).text) for k in
                                       ("X", "Y", "Z", "R00", "R01", "R02", "R10", "R11", "R12", "R20", "R21", "R22")]
            elif tag == "Vector3" and name.lower() == "size":
                node["p"]["Size"] = [float(el.find(k).text) for k in ("X", "Y", "Z")]
            elif tag == "token" and name == "Material":
                node["p"]["Material"] = int(el.text)
            elif tag == "bool":
                node["p"][name] = el.text == "true"
            elif tag in ("float", "double", "int"):
                node["p"][name] = float(el.text)
            elif tag == "string" and name == "Value":
                node["p"]["Value"] = el.text or ""
        for child in item.findall("Item"):
            walk(child, node["i"])

    tops = root.findall("Item")
    if len(tops) != 1:
        raise ValueError(f"expected one top-level item in the package, found {len(tops)}")
    walk(tops[0], -1)
    return nodes


def chunks_of(nodes):
    out, cur, size = [], [], 0
    for n in nodes:
        s = len(json.dumps(n))
        if cur and size + s > CHUNK_BYTES:
            out.append(cur)
            cur, size = [], 0
        cur.append(n)
        size += s
    if cur:
        out.append(cur)
    return [json.dumps(c).encode() for c in out]


SKY_FACES = ("bk", "dn", "ft", "lf", "rt", "up")
GAME_MODES = ["surf", "combat surf", "bhop", "awp bhop"]


def csgo_vpk():
    """CS:GO's (legacy, Source 1) pak01_dir.vpk: stock skyboxes live there. MAPCONV_CSGO_VPK overrides."""
    env = os.environ.get("MAPCONV_CSGO_VPK")
    if env and os.path.isfile(env):
        return env
    try:
        import convert
        for maps in convert.CSGO_MAP_DIRS:
            p = os.path.join(os.path.dirname(maps), "pak01_dir.vpk")
            if os.path.isfile(p):
                return p
    except Exception:  # noqa: BLE001
        pass
    return None


class VpkFiles:
    """Read files out of a VPK set (pak01_dir.vpk + pak01_NNN.vpk)."""

    def __init__(self, dir_vpk):
        sys.path.insert(0, os.path.join(ROOT, "vpk"))
        from vpkindex import read_index
        self.dir_vpk = dir_vpk
        self.entries, self.data = read_index(dir_vpk)

    def read(self, path):
        e = self.entries.get(path.lower())
        if not e:
            return None
        archive, off, ln, pre, end = e
        if archive == 0x7FFF:
            return pre + self.data[end + off:end + off + ln]
        fn = self.dir_vpk[: -len("_dir.vpk")] + f"_{archive:03d}.vpk"
        if not os.path.isfile(fn):
            return None
        with open(fn, "rb") as f:
            f.seek(off)
            return pre + f.read(ln)


def extract_sky(bsp_path, map_dir):
    """The map's skybox (worldspawn skyname -> materials/skybox/<name><face>.vtf, from the map's pakfile or the shared
    game assets) -> <map_dir>/skybox/<face>.png + sky.json. Returns (skyname, faces found)."""
    import props
    from bspfile import BspFile
    bsp = BspFile(bsp_path)
    world = next((e for e in bsp.entities() if e.get("classname") == "worldspawn"), {})
    sky = (world.get("skyname") or "").strip()
    if not sky:
        return None, []
    game = props.GameContent(bsp.pakfile())
    vpk = None
    if csgo_vpk():
        try:
            vpk = VpkFiles(csgo_vpk())
        except Exception:  # noqa: BLE001
            vpk = None
    # CS:GO "<name>_hdr" skies: the 8-bit faces are "<name>_ldr<face>" (the _hdr ones are float textures)
    names = ([sky[:-4] + "_ldr"] if sky.lower().endswith("_hdr") else []) + [sky]
    out = os.path.join(map_dir, "skybox")
    found = []
    for face in SKY_FACES:
        img = None
        for n in names:
            rel = f"materials/skybox/{n}{face}.vtf".lower()
            raw = game.read(rel) if game.has(rel) else (vpk.read(rel) if vpk else None)
            img = props.decode_vtf(raw) if raw else None
            if img is not None:
                break
        if img is None:
            continue
        if max(img.size) > 1024:  # Roblox images are at most 1024 x 1024
            img.thumbnail((1024, 1024))
        os.makedirs(out, exist_ok=True)
        img.convert("RGBA").save(os.path.join(out, face + ".png"))
        found.append(face)
    if found:
        with open(os.path.join(out, "sky.json"), "w", encoding="utf-8") as f:
            json.dump({"skyname": sky, "faces": found}, f)
    return sky, found


def sky_of(map_dir):
    try:
        with open(os.path.join(map_dir, "skybox", "sky.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d["skyname"], [x for x in d["faces"] if os.path.isfile(os.path.join(map_dir, "skybox", x + ".png"))]
    except (OSError, ValueError, KeyError):
        return None, []


def import_to_studio(package, name, info, bake=True):
    """Serves the package on 127.0.0.1:PORT until the Studio plugin has imported (and baked) it."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlparse

    map_dir = os.path.dirname(package)
    nodes = package_nodes(package)
    parts = chunks_of(nodes)
    skyname, faces = sky_of(map_dir)
    try:
        with open(os.path.join(map_dir, "skybox", "sky.json"), encoding="utf-8") as f:
            decals = json.load(f).get("decals") or {}
    except (OSError, ValueError):
        decals = {}
    job = {"id": uuid.uuid4().hex[:12], "name": name, "chunks": len(parts), "info": info, "bake": bake,
           "sky": {"name": skyname, "faces": faces, "decals": decals} if faces else None}
    result, served = {}, {"job": False}
    picked, done = threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, body, code=200):
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/job":
                if done.is_set() or served["job"]:
                    return self.send(b"{}")
                served["job"] = True
                picked.set()
                say(f"Studio found the map: importing ({len(parts)} part(s), {len(nodes)} instances)...")
                return self.send(json.dumps(job).encode())
            if q.get("job", [""])[0] == job["id"]:
                if u.path == "/chunk":
                    n = int(q.get("n", ["0"])[0])
                    if 1 <= n <= len(parts):
                        say(f"  sending part {n} / {len(parts)} to Studio")
                        return self.send(parts[n - 1])
                if u.path == "/sky" and q.get("face", [""])[0] in faces:
                    say(f"  sending skybox face {q['face'][0]} to Studio")
                    from PIL import Image
                    img = Image.open(os.path.join(map_dir, "skybox", q["face"][0] + ".png")).convert("RGBA")
                    body = {"w": img.width, "h": img.height, "data": base64.b64encode(img.tobytes()).decode()}
                    return self.send(json.dumps(body).encode())
            self.send(b'{"error":"not found"}', 404)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            path = urlparse(self.path).path
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                data = {}
            if path == "/progress" and data.get("text"):
                say(str(data["text"]))
            elif path == "/done":
                result.update(data or {"ok": False})
                done.set()
            self.send(b"{}")

    if faces:
        say(f"skybox found ({skyname}, {len(faces)} of 6 faces, saved in {os.path.join(map_dir, 'skybox')}). If you want "
            f"the skybox, it goes in ServerStorage.BspPackages.{name}.Lighting.Sky: in the Roblox Source engine game "
            "the importer uploads and sets it for you; in any other place, change that Sky's faces yourself.")
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        say(f"port {PORT} is busy (is another converter window waiting?): import skipped.")
        return False
    threading.Thread(target=server.serve_forever, daemon=True).start()
    say(f"waiting for Roblox Studio (up to {IMPORT_WAIT} s): open the game, BSP Importer menu: \"Auto importer enabled\". "
        "Ctrl+C skips.")
    try:
        if picked.wait(IMPORT_WAIT):
            done.wait()  # importing + baking can take a while on big maps; Ctrl+C stops waiting
    except KeyboardInterrupt:
        pass
    server.shutdown()
    if not picked.is_set():
        say("Studio did not pick it up. Drag the package in by hand (path above).")
        return False
    if not done.is_set():
        say("stopped waiting; Studio keeps going on its own (see Studio's Output window).")
        return False
    if not result.get("ok"):
        say(f"Studio could not import it: {result.get('error', 'unknown error')}")
        return False
    say(f"the map was imported as {result.get('path')}.")
    if result.get("renamed"):
        say("a map with that name already existed, so it was left alone and the new one got _import added to its name.")
    if result.get("sky"):
        say(f"skybox: {result['sky']}")
    if result.get("baked"):
        say(f"baked: {result['baked']}")
    elif result.get("bakeError"):
        say(f"the bake did not finish: {result['bakeError']} (run it again from Hammer > Bake; it resumes).")
    say("save the place in Studio to keep it.")
    return True


# ---------------------------------------------------------------- converting


def save_upload_config(cfg):
    path = os.path.join(ROOT, "config.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)
    say(f"saved to {path} (on this PC only; keep it private, never share or commit it).")


def upload_setup(force=False):
    """Auto upload: returns the Open Cloud config for uploading as a group, or None (no group: the Studio plugin
    uploads as the signed-in account)."""
    import upload
    cfg = None if force else upload.load_config(ask=False)
    if cfg:
        who = f"group {cfg['creator_group_id']}" if cfg.get("creator_group_id") else f"user {cfg.get('creator_user_id')}"
        say(f"uploading as {who} with the saved API key (to change it: bsp_converter.bat --setup-publishing).")
        return cfg
    if not yes("are you uploading for a group?"):
        say("without a group, the BspImporter plugin uploads in Studio as the account you are signed in with: no key "
            "needed (Studio needs the beta feature \"CreateAssetAsync Luau API\": File > Beta Features).")
        return None
    while True:
        gid = ask("group id (the number in the group's URL): ").strip()
        if not gid:
            say("no group id: uploading is skipped this time.")
            return None
        if gid.isdigit():
            break
    clear()
    say("uploading to a group needs an Open Cloud API key. To make one:")
    say("  1. open create.roblox.com/dashboard/credentials and click Create API Key (name it e.g. BSP_CONVERTER)")
    say("  2. Access Permissions: add the \"Assets\" API and tick Read and Write (nothing else is needed)")
    say("  3. leave \"Restrict IP addresses\" off (or add your IP), then click Save & Generate key and copy it")
    say(f"  4. your account must be allowed to create assets in group {gid}; keep the key private, like a password")
    say()
    key = ask("paste the API key: ").strip()
    clear()
    if not key:
        say("no API key: uploading is skipped this time.")
        return None
    cfg = {"api_key": key, "creator_group_id": gid}
    save_upload_config(cfg)
    return cfg


def upload_sky(map_dir, cfg):
    """Skybox faces -> Decal assets (as the configured group / user); ids saved in skybox/sky.json."""
    import upload
    sky, faces = sky_of(map_dir)
    if not faces:
        return
    meta_path = os.path.join(map_dir, "skybox", "sky.json")
    with open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)
    decals = meta.get("decals", {})
    for face in faces:
        if face in decals:
            continue
        say(f"  uploading skybox face {face}...")
        decals[face] = upload.upload_with_retry(os.path.join(map_dir, "skybox", face + ".png"), cfg,
                                                f"sky_{sky}_{face}", asset_type="Decal")
    meta["decals"] = decals
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f)


def ask_info(name):
    """Info for ServerStorage.BspPackages.<map>.Info (map name, author, game mode)."""
    prefix = name.split("_")[0].lower()
    mode = {"surf": "surf", "bhop": "bhop", "kz": "bhop", "climb": "bhop", "awp": "awp bhop"}.get(prefix, "")
    info = {"mapname": name, "author": "", "gamemode": mode}
    if not yes("would you like to enter the map information (map name, author, game mode)?"):
        return info
    info["mapname"] = ask(f"map name (Enter = {name}): ") or name
    info["author"] = ask("author (Enter = none): ")
    choices = " ".join(f"{m} ({i})" for i, m in enumerate(GAME_MODES, 1)) + f" or none ({len(GAME_MODES) + 1})"
    while True:
        a = ask(f"game mode: {choices} (Enter = {mode or 'none'}): ")
        if not a:
            break
        if a.isdigit() and 1 <= int(a) <= len(GAME_MODES) + 1:
            info["gamemode"] = GAME_MODES[int(a) - 1] if int(a) <= len(GAME_MODES) else ""
            break
    return info


def offer_import(package, name, bake=True):
    if not plugin_installed():
        say("to add it to the game, drag that file into Studio > ServerStorage > BspPackages (never over an existing "
            "map's package), or install the BspImporter plugin (run the converter again after deleting "
            ".bsp_converter.json).")
        return
    say("if you are using the Roblox Source engine and have the BspImporter plugin installed, you can import the map "
        "into Studio automatically.")
    if yes("would you like to do this now?"):
        import_to_studio(package, name, ask_info(name), bake=bake)


def import_folder():
    """An already converted map folder (<map>_package.rbxmx, meshes, skybox folder) -> Studio."""
    while True:
        raw = ask("enter the converted map folder: ").strip().strip('"').strip("'")
        if not raw:
            return False
        folder = os.path.abspath(os.path.expanduser(raw))
        packs = sorted(f for f in os.listdir(folder) if f.endswith("_package.rbxmx")) if os.path.isdir(folder) else []
        if packs:
            break
        say("no <map>_package.rbxmx in that folder. Paste the folder that the converter made for the map.")
    package = os.path.join(folder, packs[0])
    name = packs[0][: -len("_package.rbxmx")]
    if not sky_of(folder)[1]:  # converted before skyboxes were pulled: get them from the map's .bsp now
        import convert as conv
        bsp = conv.find_bsp(name)
        if not bsp:
            raw = ask(f"this folder has no skybox yet. Enter the {name}.bsp location to pull it (Enter = skip): ")
            bsp = conv.find_bsp(raw) if raw else None
        if bsp:
            try:
                sky, faces = extract_sky(bsp, folder)
                say(f"skybox: {sky} ({len(faces)} of 6 faces) -> {os.path.join(folder, 'skybox')}" if faces
                    else f"skybox {sky or '(none)'}: not found in the map or a CS:GO install.")
            except Exception as e:  # noqa: BLE001
                say(f"skybox skipped: {e}")
    if not plugin_installed():
        say("the BspImporter plugin is not installed: drag " + package + " into Studio > ServerStorage > BspPackages.")
        return True
    import_to_studio(package, name, ask_info(name))
    return True


def convert_one(settings, path=None):
    import convert as conv

    if not path:
        while True:
            m = ask("do you want to convert a .bsp file (1) or import an already converted map folder (2)? ")
            if m in ("1", "2"):
                break
            if not m:
                return False
        if m == "2":
            return import_folder()
    while not path:
        raw = ask("enter the exact .bsp file location: ")
        if not raw:
            return False
        path = conv.find_bsp(raw)
        if not path:
            say("no .bsp file there. Paste the full path (quotes are fine) or drag the file into this window.")
    while True:
        t = ask("do you want to use the original textures (1), replacement textures (2) or no textures (3)? ")
        if t in ("1", "2", "3"):
            break
    say("a folder with the same name as the map will be created in the current directory unless you specify an "
        "output directory.")
    dest = os.getcwd()
    if yes("do you want to specify the output directory?"):
        raw = ask("enter the output directory: ").strip().strip('"').strip("'")
        if raw:
            dest = os.path.abspath(os.path.expanduser(raw))
    os.makedirs(dest, exist_ok=True)

    # auto upload: as a group through Open Cloud (API key, during the conversion), or without a group through the
    # Studio plugin after the import (the signed-in account)
    conv.PUBLISH = None
    cfg = None
    auto = yes("do you want to automatically upload the map's meshes, textures and skybox to Roblox?")
    if auto:
        cfg = upload_setup()
        if cfg:
            import upload
            conv.PUBLISH = lambda folder, files: conv.publish_baked(
                folder, None, files, lambda p, display: upload.upload_with_retry(p, cfg, display))

    name = os.path.splitext(os.path.basename(path))[0]
    print("converting...")
    out, rep = conv.convert(path, dest, textures=(t != "3"), original_textures=(t == "1"))
    try:
        sky, faces = extract_sky(path, os.path.dirname(out))
    except Exception as e:  # noqa: BLE001  (the map works without its skybox)
        sky, faces = None, []
        print(f"  skybox skipped: {e}")
    if cfg and faces:
        try:
            upload_sky(os.path.dirname(out), cfg)
        except Exception as e:  # noqa: BLE001
            print(f"  skybox upload failed: {e}")
    clear()
    say(f"the map was converted successfully: {out}")
    say(f"({rep['batches']} meshes, {rep['collision'].get('brushes', '?')} collision brushes, "
        f"{sum(rep['map']['spawns'].values())} spawns, skybox "
        + (f"{sky} ({len(faces)} of 6 faces)" if faces else ("not in the map" if sky else "none")) + ")")
    if faces:
        say(f"reminder: the skybox images are in {os.path.join(os.path.dirname(out), 'skybox')}.")
    else:
        say("reminder: no skybox was found for this map (stock CS:GO skies need the CS:GO Source 1 files installed); "
            "it will use Roblox's default sky.")
    if cfg:
        say("the meshes and textures were uploaded during the conversion" + (" (and the skybox)." if faces else "."))
    offer_import(out, name, bake=auto and not cfg)  # no group: the Studio plugin uploads (bakes) after the import
    return True


GITHUB_REPO = "bearrambo9/bsp_converter"
REMOTE_VERSION_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/HEAD/VERSION"
VERSION_FILE = os.path.join(REPO, "VERSION")


def _version(text):
    """'1', '1.2', '2.0.1' -> a comparable tuple; anything unreadable is (0,)."""
    try:
        return tuple(int(x) for x in str(text).strip().split("."))
    except ValueError:
        return (0,)


def _git(*args, timeout=60):
    return subprocess.run(["git", "-C", REPO, *args], capture_output=True, text=True, timeout=timeout)


def can_update():
    """Updates need a git clone of the repo and git on PATH."""
    if not os.path.isdir(os.path.join(REPO, ".git")):
        return False
    try:
        return _git("--version", timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def self_update(argv, settings):
    """Every run, if updates are on: the GitHub VERSION vs the local VERSION file. A higher one on GitHub updates the
    clone quietly (local edits to tracked files are stashed, never lost) and restarts the converter on the new code in
    this same window. Offline, no git, not a clone, or any error: carries on with this version, silently."""
    if os.environ.get("BSP_CONVERTER_UPDATED") or not settings.get("auto_update") or not can_update():
        return
    import urllib.request
    try:
        with urllib.request.urlopen(REMOTE_VERSION_URL, timeout=5) as r:
            remote = r.read().decode("utf-8", "replace").strip()
    except Exception:
        return
    try:
        with open(VERSION_FILE, encoding="utf-8") as f:
            local = f.read().strip()
    except OSError:
        local = "0"
    if _version(remote) <= _version(local):
        return
    try:
        if _git("fetch", "--quiet", "origin").returncode != 0:
            return
        if _git("status", "--porcelain", "--untracked-files=no").stdout.strip():
            _git("stash", "push", "--quiet", "-m", f"bsp_converter auto-update to {remote}")
        if _git("reset", "--hard", "--quiet", "@{u}").returncode != 0:
            return
    except (OSError, subprocess.TimeoutExpired):
        return
    # the new code: run it in this window (the environment flag stops a second check)
    env = dict(os.environ, BSP_CONVERTER_UPDATED=remote)
    entry = os.path.join(REPO, "files", "src", "bsp_converter.py")
    if not os.path.isfile(entry):
        entry = os.path.abspath(__file__)
    r = subprocess.run([sys.executable, entry, *argv], env=env)
    sys.exit(r.returncode)


def first_run(settings):
    if not deps_ok():
        say("it looks like this is your first time using the converter.")
        if not yes("would you like to install the required dependencies (numpy, Pillow, scipy)?"):
            say("the converter needs them to run. Start it again when you want to install them.")
            return False
        if not install_deps():
            return False
        r = subprocess.run([sys.executable, os.path.join(HERE, "selftest.py")])
        if r.returncode != 0:
            return False
        say("dependencies installed.")
    if "auto_update" not in settings and can_update():
        settings["auto_update"] = yes("would you like the converter to update itself automatically from GitHub?")
        save_settings(settings)
    if not settings.get("plugin_asked") and not plugin_installed():
        settings["plugin_asked"] = True
        save_settings(settings)
        if yes("would you like to install the optional BspImporter plugin into Roblox Studio to make importing maps easy?"):
            install_plugin()
    return True


def main(argv):
    sys.path.insert(0, HERE)
    if "--setup-publishing" in argv:  # owner only: the Open Cloud key for mesh publishing
        upload_setup(force=True)
        return 0
    settings = load_settings()
    self_update(argv, settings)
    if not first_run(settings):
        return 1
    refresh_plugin()
    queue = [a for a in argv if a.lower().endswith(".bsp")]  # files dropped onto bsp_converter.bat
    while True:
        try:
            if not convert_one(settings, queue.pop(0) if queue else None):
                break
        except KeyboardInterrupt:
            say("cancelled.")
        except Exception as e:  # keep the window open with a readable message
            say(f"conversion failed: {e}")
        say()
        if not queue and not yes("convert another map?"):
            break
    return 0


if __name__ == "__main__":
    code = main(sys.argv[1:])
    try:
        input("Press Enter to close.")
    except EOFError:
        pass
    sys.exit(code)
