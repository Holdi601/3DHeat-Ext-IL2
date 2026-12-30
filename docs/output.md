---
title: The level files and frames
nav_order: 4
---

# The level files and frames

`<out>/<map>/<map>.glb` (the level: a 3D model of the ground) and `<map>.json`
beside it. The glb is written to
`<map>.glb.part` and renamed when complete.

| Part | What it is |
|---|---|
| `ground:<map>` | the terrain heightmap as a grid, at most `--max-grid` samples a side (default 4096: up to about 30 million triangles on the largest maps; 0: every sample), drawn with the map's ground colour: one JPEG of at most 4096 pixels a side (the game's 800 m ground tiles and its forest blocks, see [How the files are read](reading.html)) through `TEXCOORD_0`; `--no-textures` leaves it out (then one colour) |
| `water:<map>` | rivers, lakes and sea: flat quads at the water's height, one per grid cell enough of whose heightmap samples are under water (a third with the map's water mask, half without) |
| `ground:<map> towns` | the built-up footprints of towns and villages, draped 1.5 m over the ground |
| `props:<model>` | the buildings, town quarters, bridges and airfield buildings of the game's editor templates: each model once, its coarser levels in `extras.lods` (`levels`, `lodDistances`), every object an instance (`EXT_mesh_gpu_instancing`: position, turn, size) on the drawn ground; textured where the archives hold the model's texture, else in its colour; `extras.drawAs` = `structure`. The JSON's `parts.buildings` counts objects, kinds and triangles and lists the templates used |
| `plants:il2/<map>/<set>-<cell>`, `plants:il2/<map>/<set>-tile` | the forests' trees: one kind per tree set and cell of its 200 m tile (50 m cells, 100 m or whole tiles when finer ones would pass the budget), a whole tile for a full-forest block and for every tile whose cells all carry trees; each instance a cell or tile on the ground (`TRANSLATION` and the exact rows `_ROW0`..`_ROW2`, tilted with the ground); three shapes (`levels` model, cards, standin; `lodDistances` 350 and 1600 m). The JSON's `parts.forest` gives `trees` (drawn), `gameTrees` (the game's, estimated), `share`, `instances` and `kept`; past `--forest-budget` instances (default 2,500,000) the partly-forest cells are thinned evenly and a note says so; `--no-forest` leaves the trees out |

![A synthetic map's level from above, coloured by height, with its water strip; the legend gives the colours](assets/img/level-top.svg)

The JSON holds the map's **corners and latitude/longitude box** (`corners`,
`extent`), how they were found (`georeference`), the height settings
(`heightMul`, `SeaLevel`), the play area in the game's metres (`playArea`), the
frame and its origin (`frame`, `geo`), triangle counts and any `notes`.

## Frames

Two frames, `--frame`:

- `enu` (default): metres east, altitude above sea level, north of an origin on
  the WGS-84 tangent plane: the flat map the 3DHeat Watcher puts an IL-2 Tacview
  recording in (x east, y altitude, z north, drawn with z mirrored). The glb
  stores (east, altitude, -north). Convert with `--origin <lat> <lon>` set to a
  recording's `geo` (its session's reference point) and the recording lands on
  the level with no placement step; without it the map's centre is the origin,
  and the JSON's `geo` says which.
- `game`: the game's own metres as mission files have them: x north from the
  south edge, y the game's height, z east from the west edge (right-handed as it
  is, so glb = (x, y, z)). Maps that cannot be placed on the earth are written in
  this frame whatever was asked, with a note.

The level is a glTF binary with named parts, as every 3DHeat level is; the viewer's
[Levels](https://holdi601.github.io/3DHeat/levels.html) page says how it loads them.
