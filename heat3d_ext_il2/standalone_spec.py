"""
The standalone app's description of this tool (app/spec.py): the IL-2
Sturmovik installs it reads (Great Battles, and IL-2 Series: Korea as far as
it can), their maps (new ones after an update or a new map are found by
app/manifest.py), and how one map becomes a level; and Great Battles' other
content: the catalogue (planes, vehicles, guns, ammunition, flares and smoke)
and the model pack, with the item ids the install holds, so new units are
noticed too. `python -m heat3d_ext_il2.standalone_spec` runs the app from a
checkout; the release executables run the same.
"""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

from . import __version__
from .app.spec import GameSpec, Input, MapSource, Spec, Task

GREAT_BATTLES, KOREA = "Great Battles", "Korea"


def _finder(which: str):
    def find(given: str | None) -> Path | None:
        from .install import _game_name, find_installs

        return next((r for r in find_installs([given] if given else None) if _game_name(r) == which), None)

    return find


def _season_groups(game: Path) -> list[tuple[str, list[str], list[Path]]]:
    """The install's terrains: (id, its season folders, the archives they are read from). Every `height.hini` is a
    map folder, but the seasons of one map (`landscape_karelia_su`, `..._wi`, ...) name one heightmap: one terrain,
    one level. Its id is the folder that holds the heightmap (else the first season)."""
    from .gtp import read_table
    from .hini import parse_hini

    files = {}
    for archive in sorted((game / "data").glob("*.gtp")):
        if archive.name.lower().startswith(("maps", "locations")):
            for e in read_table(archive):
                files.setdefault(e.name, e)
    groups: dict[str, dict] = {}
    for name, e in sorted(files.items()):
        if not name.endswith("/height.hini"):
            continue
        hini = parse_hini(e.read())
        hm_name = hini.path("height_map") or ""
        hm = files.get(hm_name)
        if hm is None:
            continue
        folder = name.split("/")[-2]
        g = groups.setdefault(hm_name, {"folders": [], "archives": set(), "home": hm_name.split("/")[-2]})
        if folder in g["folders"]:
            continue
        g["folders"].append(folder)
        parts = [e, hm, files.get(hini.path("water_map") or ""), files.get(hini.path("water") or ""),
                 files.get(name.rsplit("/", 1)[0] + "/textures.tini")]
        g["archives"] |= {p.archive for p in parts if p is not None}
    # the editor templates that hold a terrain's buildings are its sources too: a changed template is a changed level
    from . import templates as tpl

    found = tpl.find_templates(game)
    by_map = tpl.assign(found, [f for g in groups.values() for f in g["folders"]]) if found else {}
    out = []
    for g in groups.values():
        folders = sorted(g["folders"])
        mid = g["home"] if g["home"] in folders else folders[0]
        out.append((mid, folders, sorted(g["archives"]) + sorted(by_map.get(mid, []))))
    return sorted(out)


def _maps_great_battles(game: Path) -> list[MapSource]:
    """One map per terrain (its seasons together); its sources are the archives holding its files (no decoding)."""
    out = []
    for mid, folders, archives in _season_groups(game):
        others = [f for f in folders if f != mid]
        out.append(MapSource(mid, mid, archives, ("seasons: " + ", ".join(folders)) if others else ""))
    return out


def _maps_korea(game: Path) -> list[MapSource]:
    """The one Korea map; its heightmap is found by its header in the map archives when it is extracted."""
    archives = sorted((game / "data").glob("Maps*.gtp"))
    return [MapSource("korea", "Korea", archives)] if archives else []


def _extract(game: Path, m: MapSource, out: Path, log) -> list[Path]:
    from . import cli

    code = cli.main(["extract", m.id, "--game", str(game), "-o", str(out)])
    if code != 0:
        raise RuntimeError(f"heat3d-il2-level extract exited {code}")
    folder = out / m.id
    # The level stands for all its seasons: the season folders a mission or recording names are listed with it.
    seasons = m.note[len("seasons: "):].split(", ") if m.note.startswith("seasons: ") else []
    meta = folder / f"{m.id}.json"
    if seasons and meta.is_file():
        try:
            doc = json.loads(meta.read_text(encoding="utf-8"))
            doc["seasons"] = seasons
            meta.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        except (OSError, ValueError):
            pass
    return sorted(p for p in folder.iterdir() if p.is_file() and not p.name.startswith("."))


def _build(game: Path) -> str | None:
    """The game's build as Steam records it (`appmanifest_<id>.acf` beside `common/`); the game itself keeps no
    readable version file (its exes all say 1.0.0.1). None for an install outside Steam."""
    steamapps = game.parent.parent
    if game.parent.name.lower() != "common" or not steamapps.is_dir():
        return None
    for acf in sorted(steamapps.glob("appmanifest_*.acf")):
        try:
            text = acf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        inst = re.search(r'"installdir"\s+"([^"]*)"', text)
        if inst and inst.group(1).lower() == game.name.lower():
            build = re.search(r'"buildid"\s+"(\d+)"', text)
            return f"steam build {build.group(1)}" if build else None
    return None


# ------------------------------------------------------------------ catalogue and model pack

#: The archives the catalogue and the model pack are read from (unit models, object scripts).
_CONTENT_ARCHIVES = ("planes", "vehicles", "ships", "scripts", "graphics")


def _content(cid: str, title: str, sources: list[Path], kind: str, note: str = "") -> MapSource:
    m = MapSource(cid, title, sources, note)
    m.kind = kind  # the kit's MapSource has `kind` since the content contract; set either way
    return m


def _contents(game: Path) -> list[MapSource]:
    src = sorted(a for a in (game / "data").glob("*.gtp") if a.name.lower().startswith(_CONTENT_ARCHIVES))
    if not src:
        return []
    return [
        _content("catalog", "Planes, vehicles, guns, ammunition, flares and smoke (catalogue)", src, "catalog",
                 "catalog.json: every unit, gun and ammunition type of the install"),
        _content("models", "Unit models (model pack)", src, "models",
                 "model-packs/il2: each unit's own model, for the viewer's figures"),
    ]


def _extract_content(game: Path, m: MapSource, out: Path, log) -> list[Path]:
    from . import cli

    kind = getattr(m, "kind", "")
    if kind == "catalog":
        path = out / "catalog.json"
        code = cli.main(["catalog", "--game", str(game), "-o", str(path)])
        if code != 0:
            raise RuntimeError(f"heat3d-il2-level catalog exited {code}")
        return [path]
    if kind == "models":
        pack = out.parent / "model-packs" / "il2"
        before = {p: p.stat().st_mtime_ns for p in pack.glob("*.glb")} if pack.is_dir() else {}
        code = cli.main(["models", "--game", str(game), "-o", str(pack)])
        if code != 0:
            raise RuntimeError(f"heat3d-il2-level models exited {code}")
        # Models already up to date are kept, not rewritten: the files written are the new or changed ones.
        written = [p for p in sorted(pack.glob("*.glb")) if before.get(p) != p.stat().st_mtime_ns]
        return [p for p in [pack / "model-pack.json"] + written if p.is_file()]
    raise ValueError(f"no such content: {m.id}")


def _catalog_items(game: Path) -> dict[str, list[str]]:
    """The ids the install holds (those `catalog` writes), by kind: vehicle, weapon, ammo, gadget."""
    from .modelcli import build_items

    got: dict[str, set[str]] = {}
    for it in build_items(game):
        got.setdefault(it["kind"], set()).add(it["id"])
    return {k: sorted(v) for k, v in sorted(got.items())}


def _existing(out: Path, m: MapSource) -> list[Path]:
    kind = getattr(m, "kind", "map")
    if kind == "catalog":
        return [out / "catalog.json"]
    if kind == "models":
        return [out.parent / "model-packs" / "il2" / "model-pack.json"]
    return [out / m.id / f"{m.id}.glb"]


def _content_hooks(**hooks) -> dict:
    """The content contract's GameSpec fields, those the kit in this checkout has (all of them once synced)."""
    have = {f.name for f in dataclasses.fields(GameSpec)}
    return {k: v for k, v in hooks.items() if k in have}


def _game(key: str, label: str, which: str, maps, subdir: str, content: bool) -> GameSpec:
    hooks = _content_hooks(contents=_contents, extract_content=_extract_content,
                           catalog_items=_catalog_items) if content else {}
    return GameSpec(
        key=key, label=label, find=_finder(which), subdir=subdir, build=_build, maps=maps, extract=_extract,
        existing_outputs=_existing,
        output_version="0.13.1",  # 0.13.1: whole forest tiles one instance (no thinning on the big maps); 0.13.0: forests as instanced trees; 0.12.3: buildings upright (nodes stored in the model frame); 0.12.2: bridges turned along their span; 0.12.1: textured buildings with their levels; 0.12.0: buildings; 0.9.0: ground colour, unit files v3
        platforms=("windows-x64", "linux-x64"),
        **hooks,
    )


# ------------------------------------------------------------------ the flight recorder (docs/recorder.md)

TOOL = "heat3d-il2-level"
RATES = [("50", "50 a second: everything the game sends (best)"), ("25", "25 a second"), ("10", "10 a second"),
         ("5", "5 a second"), ("2", "2 a second"), ("1", "once a second")]
TABLE_RATES = [("0", "every frame the game wrote (best)"), ("50", "at most 50 a second per unit"),
               ("10", "at most 10 a second per unit"), ("5", "at most 5 a second per unit"),
               ("1", "once a second per unit")]


def _recordings(_levels: Path) -> str:
    from .recorder.watch import default_out

    return str(default_out())


_OUT = Input("out", "Where the recorded missions go", "folder", default=_recordings)
_TABLE = Input("table", "How many places per unit", "choice", default="0", choices=TABLE_RATES,
               hint="Events (hits, kills, bail-outs ...) are always kept at their exact time.")

TASKS = [
    Task("rec-install", "Set up IL-2 for recording",
         [Input("rate", "How often your own plane's data is sent", "choice", default="50", choices=RATES,
                hint="50 a second costs the game next to nothing. Close IL-2 first.")],
         lambda v, levels: [TOOL, "recorder", "install", "--rate", v.get("rate") or "50"],
         help="switches on the game's mission reports, its own Tacview recording and its telemetry (a backup of "
              "startup.cfg is kept; Undo takes it back)", kind="quick", action="Set up"),
    Task("rec-record", "Record IL-2 flights",
         [_OUT, _TABLE],
         lambda v, levels: [TOOL, "recorder", "record", "--watch", "-o", v["out"], "--table-rate", v.get("table") or "0"],
         help="listens while you fly; each mission becomes one file when it ends", kind="live",
         action="Start recording"),
    Task("rec-convert", "Convert the last IL-2 mission",
         [_OUT, _TABLE],
         lambda v, levels: [TOOL, "recorder", "convert", "-o", v["out"], "--table-rate", v.get("table") or "0"],
         help="the newest mission the game logged, with its Tacview file and what was recorded", action="Convert"),
    Task("rec-convert-all", "Convert every IL-2 mission found",
         [_OUT, _TABLE],
         lambda v, levels: [TOOL, "recorder", "convert", "--all", "-o", v["out"], "--table-rate", v.get("table") or "0"],
         help="every mission report the game kept", action="Convert"),
    Task("rec-status", "Is IL-2 set up for recording?", [],
         lambda v, levels: [TOOL, "recorder", "status"], kind="quick", action="Check"),
    Task("rec-remove", "Undo the recording setup", [],
         lambda v, levels: [TOOL, "recorder", "remove"],
         help="takes back exactly what the setup changed in startup.cfg", kind="quick", action="Undo"),
]

SPEC = Spec(
    id="heat3d-il2",
    name="3DHeat IL-2",
    repo="Holdi601/3DHeat-Ext-IL2",
    version=__version__,
    tools={"heat3d-il2-level": "heat3d_ext_il2.cli:main"},
    default_tool="heat3d-il2-level",
    description="IL-2 Sturmovik maps as 3D levels for the 3DHeat viewer, and a flight recorder for its missions",
    module="heat3d_ext_il2.standalone_spec",
    games=[
        # Korea keeps its archives' file names hashed: its unit models are not read, so it has no catalogue here.
        _game("il2", "IL-2 Sturmovik: Great Battles", GREAT_BATTLES, _maps_great_battles, "il2", True),
        _game("il2-korea", "IL-2 Series: Korea", KOREA, _maps_korea, "il2-korea", False),
    ],
    min_free_gb=2.0,
    tasks=TASKS,
    tray=True,
    notice="Not affiliated with or endorsed by 1C Game Studios / 777 Studios.",
)

if __name__ == "__main__":
    from . import update
    from .app.entry import main

    raise SystemExit(main(SPEC, apply_source=update.apply))
