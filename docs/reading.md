---
title: How the files are read
nav_order: 5
---

# How the files are read

| Part | Status |
|---|---|
| Archives (`data/*.gtp`, Great Battles) | the file table (`S16R`, `STRMFAT?`, `DIR!`/`FILE` records) and the entries (`STRMFILE` header, data stored as is); every `Maps*.gtp` of the test install |
| `height.hini` | `height_map`, `water_map`, `heightMul`, `SeaLevel`, the play limits and `MapNW/NE/SE/SW`; every one of the test install |
| Heightmaps (`height.dat`) | the codec below; every sector of the maps decoded in full while working it out uses its bitstream exactly (at most the byte padding left over), the rest checked by header. Checked bit-exactly against the uncompressed `distlod.raw` files the game ships beside their `distlod.dat`, and against a map's own distant-LOD heightmap (correlation 0.999) |
| Heights | metres = raw x heightMul / 256 - SeaLevel x heightMul. A map's sea decodes to exactly the height its hini comments give; another's border to its `bounds_level` |
| Placement | bilinear between the hini's four corners, row 0 north, column 0 west. Checked on a map against known towns, coasts and seas (town heights within about 10 m of the real ones, the seas below sea level). The corners are a quadrilateral, not the game's own projection, so expect some hundreds of metres of error in the middle of a large map. One map family's hini carries the corners of another map (they span a fraction of its real size); this is detected, and that family is placed instead by a landmark fit: towns and airfields of the game's own location databases (`*.ldfbin`) against their real positions, rms of a couple of kilometres (towns against the airfields named after them, and coordinates of the real places to about a kilometre); the JSON lists every landmark and its residual |
| Water mask (`water.wtr`: four pyramid levels of tiles, each tile a table of 400 m blocks, each block land, full or partly water with its shape in a bit stream) | the container is read on every map (no byte left over on the files decoded in full); the shape inside a partly-water block is **not decoded**. Full blocks are water; in partly-water blocks a sample is water where the water map (`height_w.dat`, same codec as the heightmap) is above the ground, or, next to a lake, where the ground is no higher than the lake; land blocks are dry. That removes the marsh the water map alone reports as water. Rivers narrower than the output grid come out broken into pieces |
| Town footprints (the decal meshes `textures.tini` lists: `towns.mesh`, `cities.mesh`, `city_*.mesh`, `roads_fields.mesh`, ...: 25.6 km tiles of flat textured triangles) | read on every map; the faces whose texture is a town, village or industrial ground are kept. Checked against the real towns on a few maps (a town on both banks of a river, a confluence). They are footprints: the game places the buildings at run time, and the files hold no buildings |
| Buildings, bridges, airfield buildings (`data/Template/*.Group`: the mission editor's templates, loose text files) | the map files hold no buildings: towns, stations, airfields and bridges are mission objects, and the game ships them as editor templates. Read: `Block`, `Bridge` and `Ground` objects (position, turn, model; the turn `YOri` is the heading of the model's x: a block's front, a bridge's span); other objects (triggers, icons, vehicles, flags, taxi paths) are left out. A template goes with a map by name (map family, season) and only when at least half its objects lie inside the map's play area; only the objects inside are kept, and the same model within 1 m and 1 degree of another once (templates overlap). Models (`.mgm` in `Graphics*.gtp`, `Locations*.gtp`, `Sky.gtp`): a family of files, `<name>.mgm` the finest, `<L><S><name>.mgm` level of detail L in state S (0 intact, 1 destroyed); the intact files are the kind's levels, finest first, every node of each file drawn (the node names repeat such digits and are not used to choose), each as it is stored: most building, town block and bridge nodes hold their vertices in the model's frame already, others in their node's frame (told apart by the node's box, which is in the model's frame), hand-over distances from the model's `.txt` (`lod_errorN`: a sphere of that many metres under 13 pixels); a model with one file gets a simplified level (a quarter of its triangles, in colour). Textures: the `.dds` of the material's stem in `graphics/<folder>/textures/` (in `Locations*.gtp`), its summer copy `_su` on every map but a winter one; at most 512 pixels, 1024 for atlases of 2048 and more. Each object stands on the drawn ground under its origin (the template's height is one value per group). Objects a template starts damaged are drawn intact. Not read: runways (ground decals), objects only missions add |
| Forests (`forest_map.wtr`, the map's `trees/woods.wds`, `*.trk` / `*.trf`) | `woods.wds` is read completely: its sets (200 m tiles of 250 trees each: position, turn, size and model of every tree) and its layout (which set every 200 m tile of the map takes). `forest_map.wtr`'s 400 m blocks say no forest, full forest or partly forest; a partly-forest block's bit stream is Exp-Golomb coded and its `0` tokens are its forest samples (a 32 x 32 raster), so the share of forest of each block is the game's; the other tokens are not understood, so where inside the block the forest stands is approximate. Drawn as instanced trees (`plants:il2/...`): the game's tree models (trunk + leaf cards, the cards as two crossed upright cards), then the cards alone, then a stand-in; also the ground colour as before. Korea: its archives are hashed, no forest files are found, so it has no trees |
| The ground's colour (`textures.tini`: `texture_map` = `texturemap.bmp`, one pixel per 800 m ground tile, its colour a key into `[textures_color]` = the tile's `.dds`; `orientation_map` turns tiles) | read on every Great Battles map: one image of at most 4096 pixels a side over the whole heightmap, each tile a few pixels wide, brightened by 2 (the tiles are stored at about half the brightness the game shows), less on a snow map so its brightest 1 % stay at or below 250 and the snow keeps its shading. The tile key is read as `"R G B"` or as nine digits (`"001000150"`). Fine detail, bump and road textures are not drawn. Korea: its archives hold no readable `textures.tini` or tile map, so its ground keeps one colour |

## The heightmap codec

Worked out from the data files alone; no game code was read or disassembled.
Little-endian:

```text
u32 width, u32 height, u32 sectorsX, u32 sectorsY, u32 sectorSize, f32 cellSize
u32 offset[sectorsX * sectorsY]            from the start of the file, row-major, top row first
sector: u16 count (bytes that follow), u16 mode ((log2 sectorSize) << 4 | LW, LW = 4),
        then a bitstream read MSB first:
  PRE   2 * (log2(sectorSize) - 5) bits, always 0 so far
  LIT   the first sample: sign (1), n (LW bits), magnitude (n + 1 bits)
  then until the sector is full:
    0 LIT       next = previous + LIT
    1 RUN LIT   the previous sample repeats RUN times (k: 3 bits, m: k + 1 bits, RUN = m + 1),
                then (unless the sector is full) next = previous + LIT
  values are 16-bit: read them modulo 65536
```

Partial sectors at the right and bottom edges are padded and cropped. The same
codec holds the water map and the distant-LOD heightmap.

## Landmark fits

Where a map's corners cannot be used, `landmarks.py` fits an affine map from the
game's metres to the earth by least squares: game positions from the user's own
files (mission `Airfield` blocks, the career location databases), real positions
from tables of the places' published coordinates in the code. The JSON's
`georeference` carries the matrix, the origin, every landmark with its residual
and the rms.
