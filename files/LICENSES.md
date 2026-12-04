# Licensing manifest

Map geometry permission and texture licensing are separate questions. Track them separately.

## Map geometry (BSP-derived meshes, collision, lightmaps, entities)
| Map | Author | Permission to publish | Notes |
|---|---|---|---|
| bhop_cobblestone | (record) | NOT YET RECORDED | Derived from Valve's de_cbble textures (reflectivity colours only) |
| surf_utopia_v3 | (record) | NOT YET RECORDED | |
| surf_greatriver_xdre4m_era | (record) | NOT YET RECORDED | |

## Textures
- The converter ships **no Valve or map-author texture pixels**. It stores only lightmaps and the per-material average colour from `texdata.reflectivity`.
- Planned replacement library: CC0 only.
  - ambientCG (https://ambientcg.com, CC0 1.0)
  - Poly Haven (https://polyhaven.com, CC0)
  - Screaming Brain Studios (https://screamingbrainstudios.itch.io, CC0)
- Download into `assets/textures/<category>/` with one `source.txt` (URL + licence) per texture.
- Status: not downloaded. The build sandbox cannot reach these sites, and downloads on the user's machine need the user's go-ahead.

## Sounds / models
No Valve sounds or models are redistributed by this tool.
