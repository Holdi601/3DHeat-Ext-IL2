---
title: Flight recorder
nav_order: 4.5
---

# Flight recorder

**What is it?** A recorder for your IL-2 Sturmovik: Great Battles missions. It writes one `.3dheat` file per
mission for the [3DHeat](https://holdi601.github.io/3DHeat/) viewer: every plane, tank, ship, bomb and shell where
it was for its whole life, every hit, damage, kill and bail-out with who did it and with what, each unit's health
and crew over time, and your own plane's instruments up to 50 times a second.

**Read-only.** It only reads what the game writes out by itself. It changes nothing in the game; the one thing it
touches is the game's settings file, and only when you press **Set up** (with a backup and an **Undo**).

## Use it

In the app:

1. Close IL-2. Press **Set up IL-2 for recording** (choose how often your own plane's data is sent; 50 a second is
   best and costs the game next to nothing).
2. Press **Record IL-2 flights**, then play. The app can be closed: it keeps recording (icon by the clock).
3. When a mission ends, its file appears in the folder you chose (default `%LOCALAPPDATA%\3DHeat\converted\il2`, the folder the 3DHeat Library lists).

Other buttons: **Convert the last IL-2 mission**, **Convert every IL-2 mission found**, **Is IL-2 set up for
recording?** and **Undo the recording setup**.

On the command line (`heat3d-il2-level recorder ...`):

| Command | What it does |
|---|---|
| `install [--rate 50] [--no-motion] [--no-chat] [--dry-run]` | switch the game's outputs on (not while it runs) |
| `remove [--dry-run]` | take back exactly what `install` changed |
| `status [--json]` | what is on, where the files go |
| `record [--watch -o <folder>] [--table-rate 0]` | listen while you play; with `--watch` convert each mission as it ends |
| `convert [--report <file or folder>] [--acmi <file>] [--capture <file>] [--all] -o <folder>` | convert missions now |
| `watch [-o <folder>] [--once]` | convert finished missions by themselves |
| `inventory [--json]` | what the game exposes and where each item is recorded |

`--game <folder>` picks an install when it is not found through Steam. `--map landscape_<name>` and
`--levels <folder>` help place a mission whose own file is not on this computer (see *Where things are*).

## Where the data comes from

IL-2 has three official outputs; `install` switches them on in `<game>\data\startup.cfg`:

| Output | Setting | What it holds |
|---|---|---|
| Mission report | `[KEY = system] mission_text_log = 1` | every event of the mission: spawns, hits, damage, kills, bail-outs, takeoffs, landings, objectives, airfields, influence areas, players |
| The game's Tacview recording | `[KEY = track_record] tacviewrecord = 1` | every unit's place and attitude over its whole life (`data\Tracks\*.acmi`) |
| Telemetry and motion output | `[KEY = telemetrydevice]`, `[KEY = motiondevice]`: one more target `127.0.0.1:41996` / `:41997`, `enable = true`, `decimation` | your own plane up to 50 times a second |
| Chat log | `[KEY = system] chatlog = 1` | the chat |

Other programs that read the telemetry (a motion rig, SimHub, JoyPro ...) keep their targets: the recorder adds its
own line (`addr1`, `addr2`, ...). `decimation` is one setting per output (50 Hz / decimation), so they get the same
rate. Before the first change the file is copied to `startup.cfg.heat3d-recorder-backup`; **Undo** takes back only
the recorder's own changes and leaves anything you changed since.

## What is in the file

One `.3dheat` per mission at `<folder>\il2\<Map>\<Map>_<Mode>_<Type>_<date>-<id>.3dheat`, for example
`Kuban\Kuban_Single_Single-Player_2026-12-20-14-30-00.3dheat`.

- **The table** (the viewer's Tacview table): every frame of every unit from the game's recording, with all its
  properties (`Name`, `Type`, `Coalition`, `Color`, `AGL`, ...) and its state at that moment from the report:
  `Life`, `Health` (1 minus the damage shares the report gave it), `Damage`, `Hits`, `LastHitBy`, `LastWeapon`,
  `InAir`, `CrewAboard`, `CrewBailed`, `CrewKilled`, `CrewHit`, `CrewState` (for a crew member), `Group`,
  `GroupLeader`, `Kills`, `DamageDealt`, `Bullets`, `Shells`, `Bombs`, `Rockets`, `Fuel`, `Payload`,
  `WeaponMods`, `Skin`, `Airfield`, `IsPlayer`. Event rows at their exact time and place: `spawn`, `despawn`,
  `hit`, `damage`, `kill` (`death` when nobody is credited), `eject`, `takeoff`, `landing`, `sortie-end`,
  `position`, `objective`, `airfield`, and `state` for every change of a state (`Detail` says from what to what,
  `StateCause` which report line; `PlaceFrom` says where an event's place came from: `report` (the line's own
  place), `track` (the unit's recorded track at that moment), `last-known`). Every field of every report line is a column of its own (`Rpt_<FIELD>`), so a
  field a game update adds is recorded without a new recorder. Your own plane's rows carry its telemetry
  (`EAS`, `TAS`, `AOA`, `AOS`, `VerticalSpeed`, `EngineRPM`, ...), and its own events are rows too: `hit` and
  `damage` with the place on the airframe and the force (`Tel_LocalX/Y/Z`, `Tel_Force`), `fire` per round and gun,
  `launch` for bombs and rockets (mass), `explosion` (radius).
- **Near misses**, in the same table: a `nearmiss` row at each unit a shell, bomb or rocket narrowly missed, with how
  far (`missDistance`, metres from its box), on which side (`missRight`, `missUp`, `missFwd`), what kind (`missKind`:
  `beside`, `over`, `under`, `short`, or `cover` where something else was hit first) and who fired (`other`); shells within
  50 m, the rest within 200 m. [All the columns](https://github.com/Holdi601/3DHeat/blob/main/docs/near-misses.md). The game tells hits only, so these rows are worked out from the
  paths in its recording (`Inferred` is `inferred`), exact to about 5 m; a unit the report says was hit within half a
  second is none; a shell with no side and no known launcher gives no rows. The game itself flew every
  weapon, so its recorded path was free of ground and walls; only the stretch after its last place is worked out, and such
  a row at a unit that was not flying carries `missLevel` 0 (not checked against the map). `selfCheck.aim` in `match.json` counts them.
- `flight`: every telemetry and motion sample of your plane (17 instruments, every engine and gear leg; attitude,
  spin rates and body accelerations of the motion output).
- `units`: every unit once: type, country, coalition, its vehicle (for a crew member), crew, pilot, spawn and end,
  how it ended, every field the report gave it, its final states.
- `objectives`: objectives, airfields (with their owner over time), influence areas with their boundaries.
- `events`: what has no place: mission start and end, players joining and leaving, groups, the telemetry's set-up
  messages (engines, guns with projectile mass and muzzle speed, gear legs), server name, chat.
- `raw`: every report line, every line of the game's recording, every telemetry and motion message, whole.
- `coverage.json`: exposed vs recorded for this mission (below), with what the mission actually held.
- `match.json`: map, mission, mode, players, sources, rates, how the clocks were joined, the recorder's cost.

## Rates

- Positions: every frame the game wrote (**How many places per unit** limits it to 50, 10, 5 or 1 a second per
  unit; events stay at their exact time).
- Your own plane: 50 a second / decimation (**How often your own plane's data is sent**: 50, 25, 10, 5, 2 or 1).
- Report events: at the game's own tick (1/50 s).

The rates the mission really had and the recorder's own cost (its share of one CPU core, time per message) are
written into the file (`rates`, `recorder_cost` in `match.json` and the table's footer).

## Where things are

The game's recording gives latitude and longitude. The report's places are game metres (x north, z east); they
are placed by fitting them to the recording (units appear in both under the same id), else by the map's corners
from an extracted level (`heat3d-il2-level extract`), else kept in game metres. The geo origin is the viewer's
IL-2 theatre origin.

## What IL-2 does not expose

No output tells an AI's state (alert, orders, targets), damage per part of other units, fire or smoke, wounds,
or capture: these are not in the file. Speeds and engine data exist only for your own plane.

## Tacview vs this recorder

| | Tacview (IL-2's own ACMI) | This recorder |
|---|---|---|
| Every unit's place and attitude | yes | yes, the same frames |
| Hits, damage, kills with shooter and weapon | no | yes |
| Health and crew over time, bail-outs | no | yes, every change an event with its cause |
| Takeoffs, landings, sorties with ammunition and fuel | no | yes |
| Objectives, airfields, influence areas, groups | no | yes |
| Own plane's instruments, hits on it, gun fire, releases | no | yes, up to 50 Hz |
| Players, chat | author only | yes |
| Every original line and message | - | yes (`raw`) |
