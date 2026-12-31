# Changelog

## 0.13.1

- **Maps have their towns, bridges, airfields and forests.** They stand on the ground in the game's own shapes and
  pictures. The outline of a wood is approximate. Extract your maps again to get this.
- **The recorder notes near misses.** Every shell, bomb and rocket that passed close to a unit or came down beside
  it: how far, on which side, and from whom.
- **Every conversion tells you whether it is complete.** It looks for missing units, impossible positions and
  missing kills, and says what is not right.
- **Coming from 0.11.0 or older:** updating inside the old program does not work on Windows. Close it, click the
  file that ends in `windows-x64.zip` under **Assets** on this page, unpack it into a new folder and start it from
  there. Your settings stay. You do this only once: after that, updates install themselves. If you use the 3DHeat
  app, it updates its tools for you.

### Details

- Recorder: near misses. Every shell, bomb and rocket of the game's recording that passed close to a unit of another
  side, or came down beside it, gives a `nearmiss` row at that unit: how far, on which side, over, under, short or
  beside, from whom (docs/recorder.md). `missLevel` 0 marks those whose last stretch was not checked against the map.
- Every conversion checks itself: are the units there, inside the map, moving at a plausible speed,
  for the whole length, with their kills? The answer, `good` or `incomplete` with the reason, is in the
  table's footer (`heat3d_check`), in the match document (`selfCheck.check`) and on one `HEAT3D_CHECK` line per file
  (https://github.com/Holdi601/3DHeat/blob/main/docs/converters.md#the-verdict).
- Forests: a tile of a partly-forest block whose cells all carry trees is one tile instance (the same trees as its
  cells), so the forests need far fewer instances: the biggest map's 260 million trees now fit the budget whole in
  100 m cells instead of being thinned to 86 %. Past the budget the cells grow to whole 200 m tiles before any are
  left out.
- Level output version 0.13.1.
- A check for new maps reads a game's item lists and hashes its big archives again only when the game or the tool changed,
  and no longer holds the PC up while it runs.
- Everything since 0.11.0 is in this version too; the changes of 0.12.0 to 0.13.0 are listed in `CHANGELOG.md`.

## 0.13.0 (unreleased)

- Forests: the maps' trees as instanced `plants:` kinds. `woods.wds` is read completely (its tree sets, 200 m tiles
  of 250 trees with each tree's position, turn, size and model, and its layout: the set of every 200 m tile), the
  tree models (`.trk` trunk, `.trf` leaf cards) with their bark and foliage pictures (cards with alpha cut-out).
  Every tree has three shapes: the game's model (its leaf cards as two crossed upright cards), the cards alone, and
  a stand-in, switched at 350 and 1600 m.
- `forest_map.wtr`: full-forest blocks get their four tiles whole; a partly-forest block gets the share of forest
  its bit stream gives (its `0` tokens are its forest samples), in 50 m cells (100 m on maps whose 50 m cells would
  pass the budget) placed where those samples fall - the amount is the game's, the outline inside a block
  approximate (the stream's other tokens are not understood). `forest_cut.wtr` blocks with no forest take no trees.
- `--forest-budget N` (default 2,500,000 instances; past it the partly-forest cells are thinned evenly and the
  level's `parts.forest` and a note say how many of the game's trees are drawn), `--no-forest`.
- Instanced kinds may leave out rotation and scale and carry exact affine rows (`_ROW0`..`_ROW2`): a tree tile
  is tilted with the ground under it.
- Level output version 0.13.0.

## 0.12.3 (unreleased)

- Buildings, town blocks and bridges stand upright on the ground. Most of the game's building models store their
  vertices in the model's frame already, and drawing them through their node matrices as well laid them on their
  side and scattered the houses of a town block up to some hundred metres above and below the ground. Each node is
  now drawn the way it is stored, told apart by the node's box (in the model's frame). Bridges need no quarter turn
  any more: their span is model x like a block's front, so the 0.12.2 bridge turn is gone (bridges keep their
  heading and now stand upright as well).
- Model chunks of more than 65535 vertices have 32-bit indices; they were read as 16-bit (garbled triangles in the
  largest town blocks and bridges, and in the few unit models with such chunks).
- Level output version 0.12.3.

## 0.12.2 (unreleased)

- An extract that writes an empty or broken .glb (or any other empty file) is no longer recorded as
  installed: the map fails with "<file>: empty or broken glTF, not installed", and the status shows such a
  file already in the levels folder as `changed`, so the program offers to extract it again.
- Bridges are turned along their span: a bridge's `YOri` is the heading of its span (model z), a quarter turn on
  from the front (model x) that a block's `YOri` gives. 0.12.0 and 0.12.1 laid every bridge along its river.
  Measured on the maps: bridge spans against the river's direction, end-to-end spans and blocks, deck height
  against the banks (the deck is at the model's origin; on the ground under it the deck meets the banks within
  half a metre).
- Level output version 0.12.2.

## 0.12.1 (unreleased)

- Buildings are textured: the object textures are read from the `Locations*.gtp` archives (`graphics/<folder>/textures/`),
  in their summer copies on every map but a winter one, at most 512 pixels (1024 for the large atlases).
- An object model's levels of detail are its level files (`10<name>.mgm`, `20<name>.mgm`; `01`, `11`, `21` the
  destroyed states, never drawn), with the game's own hand-over distances from its `.txt` (`lod_errorN`). Every node
  of a file is drawn: 0.12.0 chose nodes by the digits in their names and so dropped most of some town blocks.
  A model with one file gets a simplified level (a quarter of its triangles, in colour).
- Bridges, buildings and other models in `Locations*.gtp` and `Sky.gtp` are found (0.12.0 looked in `Graphics*.gtp` only).
- Level output version 0.12.1.

## 0.12.0 (unreleased)

- Levels carry the maps' buildings, town quarters, bridges and airfield buildings: the objects of the game's
  mission-editor templates (`data/Template/*.Group`: `Block`, `Bridge` and `Ground`), matched to each map by name and
  season and kept only inside its play area, copies shared by overlapping templates once. Each model is written once
  as an instanced kind (`props:<model>`, `EXT_mesh_gpu_instancing`, its intact levels of detail in `extras.lods`,
  `extras.drawAs` = `structure`), every object an instance turned by its YOri and standing on the drawn ground;
  textured where the archives hold the model's texture. `extract --no-buildings` leaves them out; `extract` prints
  the objects, kinds and triangles at the finest level, the JSON's `parts.buildings` the details.
- Level output version 0.12.0: levels written by older versions count as outdated, so the app's extract writes them
  again.
- Shrunk and halved textures keep their colour where alpha is 0 or low: each channel is resized on its own
  (Pillow weights an RGBA picture's colour by its alpha, which darkened diffuses that keep their shine there).

## 0.11.0

- `extract --max-grid` defaults to 4096 (was 1024): the large maps' ground every 2nd or 3rd heightmap sample (100-150 m
  instead of 350-650 m), up to about 30 million triangles. `--max-grid 0` takes every sample, the game's own grid;
  `--max-grid 1024` gives the lighter level of before.

## 0.10.0

- Flight recorder (`heat3d-il2-level recorder install | remove | status | record | convert | watch | inventory`,
  docs/recorder.md; app buttons *Set up IL-2 for recording*, *Record IL-2 flights* (tray), *Convert ...*, *Undo*).
  Read-only, from the game's own outputs: mission reports (every AType, every field), the game's Tacview
  recording (every unit's frames) and the telemetry + motion UDP output (own plane up to 50 Hz), merged into one
  `.3dheat` per mission: the Tacview table with each unit's states (life, health, damage, hits, crew, in air,
  group, ammunition, fuel ...) on every row and every change as a `state` event with its cause, events at their
  exact time and place, side tables `flight`, `units`, `objectives`, `events`, `chat`, `raw`, plus
  `coverage.json` (exposed vs recorded). The live listener (ports 41996/41997) writes kill-safe capture files and
  measures its own cost. `install` adds its own telemetry target (others stay), keeps a backup and notes each
  change; `remove` takes back exactly those; neither runs while the game runs.
- The recorder runs beside Tacview: the game's own `.acmi` files and mission reports are only read, never moved,
  renamed or deleted, and other telemetry targets stay byte-identical through `install` and `remove` (tested).
- Vendored the shared sim-recorder files `simtable.py`, `container.py`, `match_name.py`, `match_names.py`.
- pyarrow is a dependency.

## 0.9.0

- `models`: the finest level's materials carry the game's normal map (the `_B` texture: green flipped to glTF's
  +Y up, z rebuilt, x from alpha when red is empty) and a metal/roughness image (roughness 1 minus the base
  colour's alpha, the game's shine; no metal), at most 512 px and about 2 MB per unit, JPEG q 90; the coarse and
  far levels reference none.
- `models`: a ground vehicle drawn in its summer paint (`_su`) carries its plain (winter) paint as a second look:
  glTF `KHR_materials_variants` with variants `summer` (default) and `winter` (`extras.env`), listed in the index
  entry as `variants`; winter images within their own 3 MB.
- Unit files are version 3: packs written by older versions are rebuilt by the next `models` run.
- `extract`: the ground colour on every Great Battles map: maps whose tile list writes the key as nine digits
  (`Color="001000150"`: Normandy, Rheinland, Stalingrad summer and winter, Velikie Luki) got none before. Snow
  maps are brightened less (their brightest 1 % stay at or below 250), so winter ground keeps its shading instead
  of turning plain white.
- The app's `status` calls maps and model packs written before 0.9.0 outdated (its output version was still 0.2.0),
  so the normal extract writes them again with the ground colour and the new unit files.

## 0.8.0

- `models`: every unit painted as in the game. Each part is written one primitive per material, with the
  material's base-colour image (the unit's default skin with its camouflage and markings, its other textures
  and the shared ones, read from the game's `.dds` at up to 1024 pixels), UVs and the material's colour under
  each vertex (`COLOR_0`). Canopy glass is see-through (`BLEND`), cut-out textures are `MASK`; a ground vehicle
  with a summer copy of its paint is drawn in summer paint. Unit files are version 2 (`unitVersion` in the
  index): packs written by older versions are rebuilt by the next `models` run.
- `extract`: the ground of every Great Battles map in its own colours: the game's 800 m ground tiles from its
  tile map, with the forest blocks in the forest's colour, as one image of up to 4096 pixels over the
  heightmap. `--no-textures` leaves it out. Korea's ground stays one colour (no readable tile map).
- `models --no-textures`: positions only, as before.

## 0.7.0

- `models`: every unit in the game's full detail. The finest level is the model the game draws up close
  (`<unit>.mgm`), whole: no more simplifying to about 16,000 triangles (a Bf 109 G-6 now has about 28,000,
  an He 111 H-6 61,000, the Pz.Kpfw.IV Ausf.G you drive 82,000). The coarse and far levels are the game's own
  next levels (`10_`, then the first one with at least 600 triangles); only a level the game does not have is
  simplified. A part over 65,000 vertices is split in pieces (`hull`, `hull.2`, ...; `gear.2` folds with the
  gear) for the viewer.
- Faces are wound the right way round: the viewer lit the old models' outsides as if they faced away.
- Panels the game draws on both sides (an outer skin and its inside copy on the same corners) keep only the
  side that faces out, found by looking out from each side.
- An aircraft's gunner stations (the He 111's dorsal and ventral positions) are on the model, at the place
  and turned the way its script attaches them; a station written commented out in the script is left off.
- A tank you drive: its tracks (bent along their bones by the game) are taken rigid from its next level of
  detail, so the full model has them; pieces named `_d001` (copies of intact `_d0` pieces, like the left-hand
  stowage) are kept, and so are the aircraft's navigation lights.
- A full pack is about 0.3 GB (was about 0.1 GB) and takes about half an hour.

## 0.6.0

- New maps are counted right: the seasons of one map (`landscape_karelia_su`, `_wi`, `_au` ...) share one
  heightmap and are now one map, not one each (36 map folders are 14 maps on a full install); the level lists
  its seasons (`seasons` in its `.json`).
- The game's build is shown (Steam's build number; the game keeps no version file of its own).
- `catalog`: also the guns and cannons (`weapon`), the ammunition (`ammo`: bullets, shells, bombs, rockets,
  containers, torpedoes) and the flares and smoke (`gadget`) of your install, read from its object files and
  named as the game's own logs name them, with calibre and mass.
- The window and `status` know the catalogue and the model pack as content of their own and list the units,
  guns and ammunition an update brings (when the 3DHeat extractor kit with new-content detection is in).
- The shared app (3DHeat extractor kit) with new-content detection: `status --json` reports the content
  entries (catalogue, models) and the install's new items beside the maps, `extract --content` /
  `extract content:<id>`, and `check-new [--json] [--auto-extract]`, the unattended check that skips the
  game while it runs or updates and extracts only what is new (never replaces files).
- Maps extracted before the extract record (`.heat3d-extract.json`) existed are no longer all called
  outdated: when every output is newer than the game files it was made from it counts as current
  (`"untracked": true` in `status --json`, not recorded), otherwise outdated. A game file rewritten
  within the same second as its record is compared by its content.
- `plugin.json`: the manifest 3DHeat's Games page reads to know what this tool does, which games it is
  for and how to call it. The release archive carries it and the tool's icon (`icon-64.png`) beside the
  program.

## 0.5.0

- What's new: the tanks you drive in Tank Crew are in the model pack at their true size, with a turret that turns
  and a gun that raises, and with their armour plates (thickness in mm) and modules (ammunition, fuel, engine,
  transmission, radiator...) for the 3DHeat viewer's hit analysis.
- `models`: a drivable tank or assault gun is put together from its hull and crew stations as the game does it
  (before, only the hull was read, from its inside model: no turret, and tracks and aerials that made several
  of them metres too long or tall). The gun is posed level, hatches shut, machine guns forward.
- The computer-driven tanks' turret and gun are joints in the index too (`joints`), as in the other games' packs;
  radio aerials are their own part (`aerial`) and no longer count in a vehicle's size; a wreck form some models
  keep is left out.
- `catalog`: the drivable tanks are tanks with the game's own name for them (they were marked as scenery).

## 0.4.0

- Its own icon: the 3DHeat cube with a text badge for its game (letters in 3DHeat's colours), as the
  program, window, taskbar and docs icon.
- A new window: the 3DHeat look in dark and light (follows the system, switchable), the logo and
  icon, sharp at any display scaling. Four steps: find the game (each requirement with its fix),
  choose (maps ticked when there is something to do, filters, search; jobs with their fields
  inline), work (progress, time left, cancel), done (open in 3DHeat, open the output folder, and
  for a failure what went wrong and what to do, copy details, report a problem).
- No console window on Windows: the program is a window program. From a terminal it still prints
  as before; `heat3d-il2-cli.cmd` beside it waits for it in a terminal and passes its exit code.
- The update offer in the same look: Update now / Later / Skip this version, and "Update
  automatically" from the dialog.
- CI draws every page and dialog of the window (on Linux under a virtual display) and checks the
  Windows build is a window program.

## 0.3.1

- `models`: every aircraft, vehicle, gun and ship of your install as a local 3DHeat model pack, from a new reader for the game's `.mgm` models: three levels of detail posed as the game shows the unit at rest, propellers (`rotor.N`, hub, axis, diameter), retractable landing gear (`gear`, posed down), a vehicle's turret and gun, and the hit regions (`dm`, one per piece the game can shoot away).
- `catalog`: the units with the real vehicle each one is and the names other games give it.
- `--check [--json]`: what is found and what is missing.

## 0.3.0

- A standalone program for Windows and Linux (no Python needed), built by CI with a `SHA256SUMS` file. Without
  arguments it opens a window: what is found and what is missing (Great Battles and Korea installs, disk space),
  the levels folder, the maps as new / changed by a game update / extracted by an older version / up to date,
  and extraction of the picked ones one at a time into `<levels>/il2/` (Korea: `<levels>/il2-korea/`), and
  updates.
- Each extracted map is recorded in `<levels>/il2/.heat3d-extract.json` (extractor version, size and SHA-256 of
  the archives its files are in), so maps an update adds or changes are found and only those extracted:
  `status --json`, `extract [--game il2|il2-korea] --new` / `--changed` / `--outdated` / `<map>...`,
  `--progress-json`.
- Updates ask first (update now / later / skip this version) unless automatic updates were chosen
  (`--auto-update`, the window's checkbox, or `HEAT3D_AUTO_UPDATE=1`).
- Installs are found in every Steam library on Windows and Linux (native, flatpak, Steam Deck; IL-2 under
  Proton) and in the launcher's usual folders on Windows.

## 0.2.0

- Maps whose `height.hini` carries another map's corners placed on the earth by a landmark fit.
- The game's water mask (`water.wtr`) and town footprints; `--no-water`, `--no-towns`.
- `list` counts one map in the singular.
- Installs with one pip line from the release zip, no Git needed; a pip install knows its version and updates itself with pip when a newer release is out.
- README: a quick start for new users.

## 0.1.0

- First version: IL-2 Sturmovik: Great Battles maps as 3DHeat levels; `list`, `extract`.

## Docs

Where each feature is documented
([holdi601.github.io/3DHeat-Ext-IL2](https://holdi601.github.io/3DHeat-Ext-IL2/)):

| Feature | Page |
|---|---|
| Installing, a first run | [Before you start](docs/before-you-start.md) |
| Finding installs and maps (`list`, `--game`, `HEAT3D_IL2_GAME`) | [Finding maps: list](docs/list.md) |
| Building levels (`extract` and its options, `HEAT3D_DEBUG`) | [Building levels: extract](docs/extract.md) |
| Unit models and the unit list (`models`, `catalog`, `--check`) | [Unit models](docs/models.md) |
| The `.glb` parts, the `.json`, the `enu` and `game` frames | [The level files and frames](docs/output.md) |
| Archives, the heightmap codec, water, towns, landmark fits | [How the files are read](docs/reading.md) |
| The second game, whose archives have no file table | [Archives without a file table](docs/archives-without-table.md) |
| Speed (numba), tests, the game's terms, licence | [Speed, tests, terms](docs/terms.md) |
| Every option and output key, generated | [Command reference](docs/cli-reference.md) |
| Release checklist for the docs | [Maintaining these docs](docs/maintaining.md) |
