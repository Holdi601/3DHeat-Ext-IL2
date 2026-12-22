"""The standalone app on a synthetic Great Battles install: its maps, a real extraction, and a new map found as new."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

import synth
from heat3d_ext_il2.app import entry, paths
from heat3d_ext_il2.standalone_spec import SPEC


def _archive(path: Path, folder: str) -> None:
    yy, xx = np.mgrid[0:40, 0:50]
    raw = (9000 + 30 * xx + 20 * yy).astype(np.uint16)
    corners = {"MapNW": (50.0175, 30.0), "MapNE": (50.0175, 30.035), "MapSE": (50.0, 30.035), "MapSW": (50.0, 30.0)}
    up = folder.upper()
    path.write_bytes(synth.gtp({
        f"/graphics/{folder}/height.dat": synth.height_dat(raw, 32),
        f"/graphics/{folder}/height.hini": synth.hini(rf"graphics\{up}\height.dat", None, corners, 1.0, 36.0),
    }))


@pytest.fixture
def game(tmp_path, monkeypatch):
    lib = tmp_path / "Steam"
    root = lib / "steamapps" / "common" / "IL-2 Sturmovik Battle of Stalingrad"
    (root / "data").mkdir(parents=True)
    _archive(root / "data" / "Maps.gtp", "landscape_x")
    monkeypatch.setattr(paths, "steam_roots", lambda: [lib])
    monkeypatch.delenv("HEAT3D_IL2_GAME", raising=False)
    monkeypatch.setattr("heat3d_ext_il2.install._launcher_folders", lambda: [])
    monkeypatch.setattr("heat3d_ext_il2.update.startup", lambda *a, **k: None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "appdata"))
    monkeypatch.setenv("HEAT3D_LEVELS", str(tmp_path / "levels"))
    monkeypatch.setenv("HEAT3D_NO_UPDATE", "1")
    return root


def status(capsys) -> dict:
    assert entry.main(SPEC, ["status", "--json"]) == 0
    return {g["game"]: g for g in json.loads(capsys.readouterr().out)["games"]}


def test_find_and_maps(game):
    gb, korea = SPEC.games
    assert gb.find(None) == game and korea.find(None) is None
    maps = gb.maps(game)
    assert [m.id for m in maps] == ["landscape_x"] and maps[0].sources == [game / "data" / "Maps.gtp"]


def test_install_that_gains_a_map(game, tmp_path, capsys):
    g = status(capsys)
    assert g["il2"]["found"] and not g["il2-korea"]["found"] and g["il2"]["counts"]["new"] == 1

    assert entry.main(SPEC, ["extract", "--game", "il2", "--new", "--progress-json"]) == 0
    events = [json.loads(l) for l in capsys.readouterr().out.splitlines() if l.startswith('{"event"')]
    assert events[-1] == {"event": "done", "ok": 1, "failed": 0}
    out = tmp_path / "levels" / "il2"
    assert (out / "landscape_x" / "landscape_x.glb").is_file()
    man = json.loads((out / ".heat3d-extract.json").read_text(encoding="utf-8"))
    assert "il2/landscape_x/landscape_x.glb" in man["entries"]["landscape_x"]["outputs"]

    # An update brings a map in an archive of its own: it is new, the extracted one stays current.
    _archive(game / "data" / "Maps2.gtp", "landscape_y")
    states = {m["id"]: m["state"] for m in status(capsys)["il2"]["maps"]}
    assert states == {"landscape_x": "current", "landscape_y": "new"}


def _seasons(path: Path, home: str, others: list[str]) -> None:
    """A map whose seasons name one heightmap (as Great Battles' `_su`/`_wi` folders do)."""
    yy, xx = np.mgrid[0:40, 0:50]
    raw = (9000 + 30 * xx + 20 * yy).astype(np.uint16)
    corners = {"MapNW": (50.0175, 30.0), "MapNE": (50.0175, 30.035), "MapSE": (50.0, 30.035), "MapSW": (50.0, 30.0)}
    files = {f"/graphics/{home}/height.dat": synth.height_dat(raw, 32)}
    for f in [home] + others:
        files[f"/graphics/{f}/height.hini"] = synth.hini(rf"graphics\{home.upper()}\height.dat", None, corners, 1.0, 36.0)
    path.write_bytes(synth.gtp(files))


def test_seasons_of_one_map_are_one_level(game, tmp_path, capsys):
    _seasons(game / "data" / "Maps2.gtp", "landscape_y_su", ["landscape_y_wi", "landscape_y_au"])
    maps = {m.id: m for m in SPEC.games[0].maps(game)}
    assert sorted(maps) == ["landscape_x", "landscape_y_su"]
    assert maps["landscape_y_su"].note == "seasons: landscape_y_au, landscape_y_su, landscape_y_wi"
    assert {m["id"]: m["state"] for m in status(capsys)["il2"]["maps"]} == {"landscape_x": "new", "landscape_y_su": "new"}

    assert entry.main(SPEC, ["extract", "--game", "il2", "landscape_y_su"]) == 0
    capsys.readouterr()
    meta = json.loads((tmp_path / "levels" / "il2" / "landscape_y_su" / "landscape_y_su.json").read_text(encoding="utf-8"))
    assert meta["seasons"] == ["landscape_y_au", "landscape_y_su", "landscape_y_wi"]


def test_a_maps_templates_are_its_sources(game):
    """The editor templates holding a map's buildings: a changed template is a changed level."""
    _seasons(game / "data" / "Maps2.gtp", "landscape_y_su", ["landscape_y_wi"])
    (game / "data" / "Template").mkdir(parents=True, exist_ok=True)
    tpl = game / "data" / "Template" / "Y_ALL.Group"
    tpl.write_text("Group\n{\n}\n", encoding="cp1251")
    maps = {m.id: m for m in SPEC.games[0].maps(game)}
    assert maps["landscape_y_su"].sources[-1] == tpl
    assert tpl not in maps["landscape_x"].sources


def test_build_from_the_steam_manifest(game):
    steamapps = game.parent.parent
    (steamapps / "appmanifest_307960.acf").write_text(
        '"AppState"\n{\n\t"appid"\t\t"307960"\n\t"installdir"\t\t"IL-2 Sturmovik Battle of Stalingrad"\n'
        '\t"buildid"\t\t"123456"\n}\n', encoding="utf-8")
    assert SPEC.games[0].build(game) == "steam build 123456"
    assert SPEC.games[0].build(game.parent.parent.parent) is None


WEAPON = b'\nName = "MG 17"\n\nGage = 7.92 // [mm]\n\nMass = 10.2 // [kg]\nShotRate = 0\n'
BOMB = b'Class_name = "CBallistics"\nobject_name = "BOMB_GER_SC50"\nVisualImage=0,"x.mgm",false\nMass=50\t\t//kg\n'
ROCKET = b'Class_name = "CRocket"\nobject_name = "RKT_GER_R4M"\nMass=3.85\n'
FLARE = b'Class_name = "CBallistics"\nobject_name = "FlareRed"\nMass=0.05\n'
SHELL = b'Class_name = "CBatchBallistics"\nobject_name = "SHELL_GER_20x82_HE"\nMass=0.092\n'


def test_catalogue_has_guns_ammunition_and_gadgets(game, tmp_path):
    from heat3d_ext_il2 import arms
    from heat3d_ext_il2 import standalone_spec as sp

    w = "/luascripts/worldobjects/"
    (game / "data" / "Planes.gtp").write_bytes(synth.gtp({"/graphics/planes/readme.txt": b"no models"}))
    (game / "data" / "Scripts.gtp").write_bytes(synth.gtp({
        w + "weapons/_mg17.txt": WEAPON, w + "ballistics/bombs/bomb_ger_sc50.txt": BOMB,
        w + "ballistics/bombs/rkt_ger_r4m.txt": ROCKET, w + "ballistics/flarered.txt": FLARE,
        w + "ballistics/projectiles/shell_ger_20x82_he.txt": SHELL,
        w + "ballistics/projectiles/shell_ger_20x82_he.bin": b"\x00\x01",
    }))
    got = {i["id"]: (i["kind"], i["class"], i["numbers"]) for i in arms.read(game)}
    assert got == {
        "MG 17": ("weapon", "gun", {"calibreMm": 7.92, "massKg": 10.2}),
        "BOMB_GER_SC50": ("ammo", "bomb", {"massKg": 50.0}),
        "RKT_GER_R4M": ("ammo", "rocket", {"massKg": 3.85}),
        "FlareRed": ("gadget", "flare", {"massKg": 0.05}),
        "SHELL_GER_20x82_HE": ("ammo", "shell", {"massKg": 0.092}),
    }
    contents = sp._contents(game)
    assert [(c.id, c.kind) for c in contents] == [("catalog", "catalog"), ("models", "models")]
    assert contents[0].sources == [game / "data" / "Planes.gtp", game / "data" / "Scripts.gtp"]
    items = sp._catalog_items(game)
    assert items == {"ammo": ["BOMB_GER_SC50", "RKT_GER_R4M", "SHELL_GER_20x82_HE"], "gadget": ["FlareRed"],
                     "weapon": ["MG 17"]}

    out = tmp_path / "levels" / "il2"
    assert sp._extract_content(game, contents[0], out, lambda m: None) == [out / "catalog.json"]
    doc = json.loads((out / "catalog.json").read_text(encoding="utf-8"))
    assert {i["id"] for i in doc["items"]} == {"MG 17", "BOMB_GER_SC50", "RKT_GER_R4M", "FlareRed", "SHELL_GER_20x82_HE"}
    assert [p.name for p in sp._existing(out, contents[0]) if p.exists()] == ["catalog.json"]
    assert not SPEC.games[1].__dict__.get("contents")  # Korea: no catalogue
