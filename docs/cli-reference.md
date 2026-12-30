---
title: Command reference
nav_order: 90
---

# Command reference

Generated from the code by `tools/gen_docs_reference.py`: do not edit by hand.
The other pages explain each command step by step.

## `heat3d-il2-level`

```text
usage: heat3d-il2-level [-h] [--version] [--check] [--json] [--levels LEVELS]
                        {recorder,list,extract,models,catalog} ...

IL-2 Sturmovik maps into 3DHeat .glb levels

positional arguments:
  {recorder,list,extract,models,catalog}
    recorder            the flight recorder (`recorder --help`)
    list                list the maps found
    extract             extract maps
    models              every aircraft, vehicle, gun and ship model as a local 3DHeat
                        model pack
    catalog             the units of your install as <levels>/il2/catalog.json

options:
  -h, --help            show this help message and exit
  --version             show program's version number and exit
  --check               say what is found and what is missing, then stop
  --json                with --check: as one JSON object
  --levels LEVELS       the 3DHeat levels folder (default: HEAT3D_LEVELS)
```

## `list`

```text
usage: heat3d-il2-level list [-h] [--game GAME]

options:
  -h, --help   show this help message and exit
  --game GAME  an IL-2 folder (repeatable; default: found through Steam)
```

## `extract`

```text
usage: heat3d-il2-level extract [-h] [--all] -o OUT [--game GAME]
                                [--max-grid MAX_GRID] [--frame {enu,game}]
                                [--origin LAT LON] [--no-water] [--no-towns]
                                [--no-buildings] [--no-forest] [--forest-budget N]
                                [--no-textures] [--skip-existing]
                                [maps ...]

positional arguments:
  maps                 map names as `list` prints them (wildcards allowed)

options:
  -h, --help           show this help message and exit
  --all                every map; seasons that share a heightmap and water map are
                       written once
  -o, --out OUT        output folder; each map goes in <out>/<map>/
  --game GAME          an IL-2 folder (repeatable)
  --max-grid MAX_GRID  heightmap samples a side at most (default 4096: the large maps
                       every 2nd or 3rd sample; 0: every sample, the game's own grid -
                       files of a gigabyte and more; 1024: the lighter level of 0.10)
  --frame {enu,game}   enu: metres east/altitude/north of --origin, like the watcher's
                       Tacview tables (default); game: the game's own metres (x north,
                       y up, z east)
  --origin LAT LON     origin of the enu frame (a recording's geo); default: the map's
                       centre
  --no-water           leave the water out
  --no-towns           leave the town footprints out
  --no-buildings       leave the buildings, bridges and airfield buildings (the editor
                       templates' objects) out
  --no-forest          leave the forests' trees out
  --forest-budget N    placed tree groups a level holds at most (default 2500000; past
                       it the cells grow to 100 m, then whole 200 m tiles, and only
                       then are cells thinned evenly and the level says so; 0: no
                       limit)
  --no-textures        leave the ground's colour image out
  --skip-existing      leave maps whose .glb exists
```

## Output

### `<map>.glb` parts

Parts of the test level: `ground:<map>`, `water:<map>` (a map with town footprints adds `ground:<map> towns`).

### `<map>.json`

Top-level keys: `format`, `tool`, `game`, `map`, `files`, `heightmap`, `notRead`, `playArea`, `corners`, `extent`, `georeference`, `frame`, `geo`, `parts`, `seconds`.
