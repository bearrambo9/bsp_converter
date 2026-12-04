# BSP Converter

Turns a Source engine map (`.bsp`) into a map for our Roblox game. You run one script and drag one file into Studio.

## Getting it

1. Install **Python 3.8+** from https://www.python.org/downloads/ (tick **pip** and **Add python.exe to PATH**).
2. Optional, for automatic updates: install **git** (https://git-scm.com/download/win).
3. Get the converter: `git clone https://github.com/bearrambo9/bsp_converter` (or GitHub Desktop: Clone repository).
   A ZIP download works too, but cannot update itself.

## Running it

Double-click **`bsp_converter.bat`** (or drop .bsp files on it). It first lists what your PC has (Python, pip, numpy,
Pillow, scipy, git, the Studio plugin) and says how to get anything missing; it can install the Python packages for you.
Then the converter asks, in order: install the Studio plugin (first run), turn on automatic updates (first run, git
clone only), convert a .bsp (1) or import a converted folder (2), the .bsp path, textures (original / replacement CC0
/ none), the output folder, uploading, and the map's details. Converted maps go to `output\<map>\`.

With the **BspImporter** Studio plugin (toolbar "BSP Converter"), the converter imports the map straight into
ServerStorage.BspPackages.<map> (never over an existing map: a duplicate gets `_import`). Without it, drag
`output\<map>\<map>_package.rbxmx` into ServerStorage > BspPackages, never over an existing map's package.

## Updates

`VERSION` holds a number. With updates on, every run compares GitHub's `VERSION` with yours; if GitHub's is higher the
converter updates itself (your own edits to its files are stashed, not lost) and starts on the new version without
asking. **To release: push your changes and raise `VERSION`.**

Every run also checks the installed BspImporter Studio plugin: if it differs from the converter's copy (an update
changed it), it is replaced and the converter tells you to restart Studio. It never installs the plugin unless you
said yes to it.

## Layout

    bsp_converter.bat     the only thing to open
    README.md, VERSION    this page, the version number
    files\                the converter: src\ (code + studio_plugin\), vpk\ (VPK reader), texture_library\ (CC0
                          replacement textures), assets\shared (stock CS:GO models from your own install, not shipped),
                          LICENSES.md, config.json (owner's upload key: private, never committed)
    output\               converted maps (not committed)

**Publishing meshes / uploading is owner-only** (config.json). Without it the map still works: its meshes build on
each player's device.

## What it does, and why

| Step | What happens | Why |
|---|---|---|
| Geometry | Reads the compiled map faces straight from the BSP and joins them into a few hundred meshes by area and material. | Exact shapes, and far fewer parts than the old import (Utopia: 8,155 → 971 meshes). |
| Materials | Swaps every Valve texture for one from our CC0 library (`texture_library\`, shipped with the converter), picked by type (concrete, metal, wood…) and colour. | We can't ship Valve's textures. Unknown or stylised materials (surf ramps) keep their own colour. |
| Lighting | Bakes the map's original lightmaps into the meshes, splitting faces where the light changes. Roblox lighting stays flat. | The map looks lit the way its author lit it, and nothing is lit twice. |
| Publishing | Uploads the meshes to Roblox once as normal mesh assets. | Players download ready-made meshes like any other asset, instead of every device building them while loading. Fastest and lightest option, best for low-end devices. |
| Collision | Exports the map's real brush collision. | Movement, bullets and footsteps use the same solid shapes as Source. |
| Entities | Turns triggers, teleports, push zones, buttons, doors, breakables, ladders, spawns and weapons into game objects, with their inputs and outputs. | They work in game without setup. |
| Light probes | Saves the map's ambient light samples. | Your gun and other players get darker in shadow and coloured under coloured light. |

If you skip publishing, the map still works. Each player's device then builds the meshes while the map loads. That is slower, and it needs *Experience Settings > Security > Allow Mesh / Image APIs* turned on.

## Files

- `files\src\bsp_converter.py`: the wizard (what bsp_converter.bat runs). `files\src\convert.py`: the conversion
  (also usable from a command line). `bspfile.py`, `materials.py`, `bspcollision.py`, `mapfolder.py`, `texlib.py`,
  `glb.py`, `props.py`, `water.py`, `origtex.py`, `upload.py`: the parts it uses. `selftest.py`: setup check.
- `output\<map>\`: `<map>_package.rbxmx` (the map), `<map>_collision.rbxmx`, `<map>_report.json`, mesh .glb files,
  `skybox\`.

## Not supported yet

- Displacements (terrain made of displacement faces).
- Static props (`prop_static` models).
- Rotating doors.
- One-way glass (both sides are see-through).
- Moving trains.

The report lists what a map uses that isn't supported.


## Water

Water works by itself on converted maps. The converter reads every water brush from the BSP (`SourceWater`), and the game uses those exact volumes for swimming. The water surfaces get the shared water texture.

To add water to a map you build yourself in Roblox:
1. Add a Part where the water should be (any size, rotation allowed).
2. Set `CanCollide` off and make it look like water (transparent, Glass, any colour).
3. Add the attribute `SourceWater` = true (or the CollectionService tag `SourceWater`). Optional: `WaterType` = "slime".

Only the part's box matters. Swimming, the underwater view and the splash sounds all use it.

## Packed models (Session 8)
Static props (the BSP's `sprp` game lump) and `prop_*` entities whose model is packed in the map's pakfile are converted
(`props.py`: MDL v44-49, VVD, VTX dx90, PHY): visual triangles with the model's own texture (decoded from the packed VTF,
max 512 px) go to their own `<map>_props_<n>.glb` files, and every PHY convex solid of a solid prop becomes a
CONTENTS_SOLID brush appended to SourceCollision (exact axial bounds + the hull's planes). Models only in the game's
VPKs (stock CS:GO props, weapon models) cannot be read and are listed under `props.missing_models` in the report.
This is what restored surf_utopia_v3's big ramps (models/utopia/ramp3.mdl, ramp5.mdl) and Greatriver's button bells.

## Buttons
Visible faces of func_button / func_rot_button / momentary_rot_button use the library texture `button_default`
(files/texture_library/button, category "button"); materials named *button* / *btn* / *switch* use it too.

## Original textures (default)

`convert <map.bsp>` uses the map's own textures (pakfile VMT -> `$basetexture` VTF, following cubemap "patch" includes) at 512px
and writes to `output/<map>/`. Materials the map doesn't pack (stock game textures) and water fall back to the CC0 library.
`--library-textures` = old behaviour (library only). The original images belong to the map author / Valve.
