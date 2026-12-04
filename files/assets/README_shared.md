# Shared stock game assets

Stock CS:GO models (and their materials) that maps reference but do not carry in their pakfile, extracted from the
game's VPKs (`csgo/pak01_*.vpk`) by `tools/vpk/extract.py`, laid out by their game paths. The converter
(`props.GameContent`) looks here after the map's pakfile, the same order Source resolves content, so stock props such as
the metal ladder `models/props_equipment/metalladder002.mdl` are converted (mesh, texture, physics hull) on every map
automatically. For local development only (Valve content: do not redistribute).

Add more: `python3 tools/vpk/extract.py` with the paths (see `tools/vpk/README` in the session notes), or rerun the
Session 11 helper that extracts every model listed by `props.missing_placements` for a set of maps.
