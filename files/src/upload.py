"""Publishes the baked map meshes (<map>_visual_<n>.glb) to Roblox as Model assets through Open Cloud, so the game
loads them as ordinary static MeshParts instead of building meshes on every player's device.

One-time setup (asked for on the first run, saved in config.json next to this file - keep that file private):
    api_key          an Open Cloud API key with the Assets API (read + write) permission
                     (create.roblox.com > Creator Hub > Open Cloud > API Keys > Create API Key)
    creator_user_id  your Roblox user id (the number in your profile URL), or creator_group_id for a group

    publish(files) -> [asset ids]   uploads each file and waits until Roblox has processed it
"""
import json
import mimetypes
import os
import time
import urllib.error
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(os.path.dirname(HERE), "config.json")  # tools/bsp_converter/files/config.json
API = "https://apis.roblox.com/assets/v1"


def load_config(ask=True):
    cfg = {}
    if os.path.isfile(CONFIG):
        cfg = json.load(open(CONFIG))
    if cfg.get("api_key") and (cfg.get("creator_user_id") or cfg.get("creator_group_id")):
        return cfg
    if not ask:
        return None
    print()
    print("To publish the map meshes, the converter needs a Roblox Open Cloud API key (one time only).")
    print("  create.roblox.com > Open Cloud > API Keys > Create API Key, add 'Assets API' with Read + Write,")
    print("  and allow your IP (or 0.0.0.0/0). Press Enter with nothing to skip publishing.")
    try:
        key = input("API key: ").strip()
    except EOFError:
        return None
    if not key:
        return None
    uid = input("Your Roblox user id (numbers only): ").strip()
    cfg = {"api_key": key, "creator_user_id": uid}
    json.dump(cfg, open(CONFIG, "w"), indent=1)
    print(f"Saved to {CONFIG} (keep this file private).")
    return cfg


def _request(method, url, key, body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method, headers={"x-api-key": key, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {url} -> {e.code}: {e.read().decode(errors='replace')[:400]}")


def upload_one(path, cfg, display_name, asset_type="Model"):
    creator = {"groupId": str(cfg["creator_group_id"])} if cfg.get("creator_group_id") else {"userId": str(cfg["creator_user_id"])}
    request = {"assetType": asset_type, "displayName": display_name[:50],
               "description": "BSP map content (tools/bsp_converter)", "creationContext": {"creator": creator}}
    boundary = uuid.uuid4().hex
    data = open(path, "rb").read()
    ctype = ("model/gltf-binary" if path.endswith(".glb") else "image/png" if path.endswith(".png")
             else (mimetypes.guess_type(path)[0] or "application/octet-stream"))
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"request\"\r\n\r\n{json.dumps(request)}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"fileContent\"; filename=\"{os.path.basename(path)}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    op = _request("POST", f"{API}/assets", cfg["api_key"], body, {"Content-Type": f"multipart/form-data; boundary={boundary}"})
    for _ in range(120):
        if op.get("done"):
            resp = op.get("response") or {}
            if "assetId" not in resp:
                raise RuntimeError(f"upload of {os.path.basename(path)} failed: {json.dumps(op)[:400]}")
            state = (resp.get("moderationResult") or {}).get("moderationState")
            if state and state not in ("Approved", "Reviewing"):
                print(f"  warning: {os.path.basename(path)} moderation state {state}")
            return int(resp["assetId"])
        time.sleep(3)
        op = _request("GET", f"{API}/operations/{op['operationId']}", cfg["api_key"])
    raise RuntimeError(f"upload of {os.path.basename(path)} did not finish in 6 minutes")


def upload_with_retry(path, cfg, display_name, attempts=5, asset_type="Model"):
    for attempt in range(1, attempts + 1):
        try:
            return upload_one(path, cfg, display_name, asset_type)
        except RuntimeError:
            if attempt == attempts:
                raise
            time.sleep(5)


def publish(folder, files, cfg):
    ids = []
    for f in files:
        print(f"..publishing {f['file']} ({f['bytes'] / 1e6:.1f} MB)", flush=True)
        for attempt in range(1, 4):
            try:
                ids.append(upload_one(os.path.join(folder, f["file"]), cfg, os.path.splitext(f["file"])[0]))
                break
            except RuntimeError as e:  # Roblox sometimes fails an import with "Unknown Error": try again
                if attempt == 3:
                    raise
                print(f"  retrying ({e})")
                time.sleep(5)
    return ids


if __name__ == "__main__":
    import sys
    if "--setup" in sys.argv:
        if os.path.isfile(CONFIG):
            os.replace(CONFIG, CONFIG + ".old")
        print("Saved." if load_config(ask=True) else "Nothing saved.")
