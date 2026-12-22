"""The buildings, bridges and airfield buildings of a level: the editor templates' objects on synthetic files."""

from __future__ import annotations

import json
import re
import struct

import numpy as np
import pytest

import synth
import synth_mgm
from test_il2 import _source
from test_textures import dds, flat
from heat3d_ext_il2 import templates as tpl
from heat3d_ext_il2.level import bilinear_latlon, build, tangent
from heat3d_ext_il2.levelobjects import kind_distances, lod_state, model_shapes, yaw_quaternions
from heat3d_ext_il2 import mgm

GROUP = r"""Group
{
  Name = "Everything";
  Index = 1;
  Desc = "";
  Group
  {
    Name = "lay_test_01";
    Block
    {
      Name = "Block";
      Index = 2;
      LinkTrId = 0;
      XPos = 2000.000;
      YPos = 66.068;
      ZPos = 2500.000;
      XOri = 0.00;
      YOri = 90.00;
      ZOri = 0.00;
      Model = "graphics\blocks\house.mgm";
      Script = "LuaScripts\WorldObjects\Blocks\house.txt";
      Country = 0;
      Desc = "a { brace and a ; in text";
      Durability = 25000;
      Damaged
      {
        0 = 1;
        1 = 0;
        2 = 1;
      }
    }
    Block
    {
      Name = "Block";
      XPos = 2000.300;
      YPos = 66.068;
      ZPos = 2500.200;
      XOri = 0.00;
      YOri = 90.40;
      ZOri = 0.00;
      Model = "graphics\blocks\house.mgm";
    }
  }
  Block
  {
    XPos = 1500.0;
    YPos = 66.068;
    ZPos = 1000.0;
    YOri = 0.00;
    Model = "graphics\blocks\HOUSE.mgm";
  }
  Bridge
  {
    Name = "Bridge1";
    XPos = 1000.0;
    YPos = 66.068;
    ZPos = 3000.0;
    YOri = 45.0;
    Model = "graphics\bridges\br.mgm";
  }
  Ground
  {
    XPos = 2500.0;
    YPos = 66.068;
    ZPos = 1500.0;
    YOri = 10.0;
    Model = "graphics\grounds\apron.mgm";
  }
  Block
  {
    XPos = 9000.0;
    YPos = 66.068;
    ZPos = 1000.0;
    YOri = 0.00;
    Model = "graphics\blocks\house.mgm";
  }
  Vehicle
  {
    XPos = 1200.0;
    ZPos = 1200.0;
    Model = "graphics\vehicles\truck\truck.mgm";
  }
  MCU_Icon
  {
    XPos = 1200.0;
    ZPos = 1200.0;
  }
}
"""


def test_template_reader_keeps_buildings_bridges_and_grounds():
    objs = tpl.parse_group(GROUP)
    assert list(objs.kind) == ["blocks", "blocks", "blocks", "bridges", "grounds", "blocks"]
    assert [objs.path(i) for i in range(3)] == ["graphics/blocks/house.mgm"] * 3  # one spelling, one model
    assert objs.models == ["graphics/blocks/house.mgm", "graphics/bridges/br.mgm", "graphics/grounds/apron.mgm"]
    assert objs.pos[0].tolist() == [2000.0, 66.068, 2500.0] and objs.ori[0].tolist() == [0.0, 90.0, 0.0]
    assert objs.damaged.tolist() == [2, 0, 0, 0, 0, 0]  # two sub-objects marked destroyed
    assert objs.ori[3, 1] == 45.0  # missing XOri/ZOri read as 0


def test_dedupe_same_model_close_and_turned_alike():
    objs = tpl.parse_group(GROUP)
    kept, dropped = tpl.dedupe(objs)
    assert dropped == 1 and len(kept) == 5  # the copy 0.36 m away, 0.4 degrees turned
    turned = tpl.parse_group(GROUP.replace("YOri = 90.40;", "YOri = 180.0;"))
    assert tpl.dedupe(turned)[1] == 0
    far = tpl.parse_group(GROUP.replace("XPos = 2000.300;", "XPos = 2003.0;"))
    assert tpl.dedupe(far)[1] == 0
    # 359.8 and 0.1 degrees are turned alike
    wrap = tpl.parse_group(GROUP.replace("YOri = 90.00;", "YOri = 359.8;").replace("YOri = 90.40;", "YOri = 0.1;"))
    assert tpl.dedupe(wrap)[1] == 1
    # across templates: the first one's copy wins
    both, dropped = tpl.dedupe(tpl.concat([objs, objs]))
    assert dropped == 7 and len(both) == 5


def test_inside_limits():
    objs = tpl.parse_group(GROUP)
    assert tpl.inside(objs, (0, 0, 3000, 4000)).tolist() == [True] * 5 + [False]
    assert tpl.inside_share(objs, (0, 0, 3000, 4000)) == pytest.approx(5 / 6)


@pytest.mark.parametrize("family,words,ok", [
    ("alpha", ["alpha"], True),
    ("alphaville", ["alpha"], True),  # one a prefix of the other
    ("alp", ["alpha"], False),  # too short for a prefix
    ("dharbour", ["deltaharbour"], True),  # first letter + the end of the name
    ("elima", ["echo", "lima"], True),
    ("quietown", ["qt"], True),  # a short folder name: the template word's initials
    ("townquiet", ["qt"], False),
    ("bravo", ["alpha"], False),
    ("bravo", [], False),
])
def test_template_names_match_map_folders(family, words, ok):
    assert tpl.names_match(family, words) is ok


def test_assign_templates_to_maps_by_name_and_season(tmp_path):
    names = ["Alphaville_ALL", "Alphaville_Towns", "Bravo_ALL_su", "Bravo_ALL_wi", "Bravo_Bridges", "Dharbour_scene",
             "Quietown_AF", "Zulu_ALL"]
    paths = [tmp_path / f"{n}.Group" for n in names]
    maps = ["landscape_alpha_s", "landscape_alpha_w", "landscape_bravo_su", "landscape_bravo_wi", "landscape_bravo_au",
            "landscape_deltaharbour_su", "landscape_qt", "landscape", "landscape_summer"]
    got = {m: sorted(p.stem for p in ps) for m, ps in tpl.assign(paths, maps).items()}
    assert got["landscape_alpha_s"] == ["Alphaville_ALL", "Alphaville_Towns"]
    assert got["landscape_alpha_w"] == ["Alphaville_ALL", "Alphaville_Towns"]  # no season in the names: every season
    assert got["landscape_bravo_su"] == ["Bravo_ALL_su", "Bravo_Bridges"]
    assert got["landscape_bravo_wi"] == ["Bravo_ALL_wi", "Bravo_Bridges"]
    assert got["landscape_bravo_au"] == ["Bravo_ALL_su", "Bravo_Bridges"]  # no autumn template: the summer one
    assert got["landscape_deltaharbour_su"] == ["Dharbour_scene"]
    assert got["landscape_qt"] == ["Quietown_AF"]
    assert got["landscape"] == got["landscape_summer"] == ["Zulu_ALL"]  # names no map: the unnamed maps


def test_folder_and_template_words():
    assert tpl.folder_words("landscape_alpha_s") == (["alpha"], "su")
    assert tpl.folder_words("landscape_echo_lima") == (["echo", "lima"], None)
    assert tpl.folder_words("landscape_alpha_su_early") == (["alpha"], "su")
    assert tpl.folder_words("landscape_autumn") == ([], "au")
    assert tpl.template_words("Bravo_ALL_wi") == ("bravo", "wi")
    assert tpl.template_words("Bravo_ALL_AF_TAXI_PATHS") == ("bravo", None)


# --- models ----------------------------------------------------------------------------------------------------------

def _box(c, size):
    """A box wound as the game winds its faces: clockwise seen from outside."""
    v, f = synth_mgm.box(c, size)
    return v, f[:, ::-1]


def _house() -> bytes:
    """A 10 m long (x, its front), 4 m high, 6 m wide house; its ruin (`01`) and its far shape (`10`)."""
    root = synth_mgm.Node("Scene Root")
    body = synth_mgm.Node("00_body", root)
    body.mesh = _box((0, 2, 0), (10, 4, 6))
    ruin = synth_mgm.Node("01_body_ruin", root)
    ruin.mesh = _box((0, 0.5, 0), (10, 1, 6))
    far = synth_mgm.Node("10_body", root)
    far.mesh = _box((0, 2, 0), (10, 4, 6))
    smoke = synth_mgm.Node("00_smoke", root)
    smoke.mesh = _box((0, 8, 0), (1, 1, 1))
    return synth_mgm.build(root, [])


def _bridge() -> bytes:
    root = synth_mgm.Node("Scene Root")
    deck = synth_mgm.Node("Bridge", root)
    deck.mesh = _box((0, 1, 0), (40, 2, 8))
    return synth_mgm.build(root, [])


def test_model_shapes_intact_levels_finest_first():
    shapes = model_shapes(mgm.read(_house()))
    assert len(shapes) == 2 and [sum(len(p.f) for p in s) for s in shapes] == [12, 12]
    v = shapes[0][0].v
    assert v.min(0).tolist() == pytest.approx([-5, 0, -3]) and v.max(0).tolist() == pytest.approx([5, 4, 3])
    # faces counter-clockwise from outside: the top's normal points up
    p = shapes[0][0]
    tri = p.v[p.f]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    top = tri[:, :, 1].min(1) > 3.9
    assert (n[top][:, 1] > 0).all()
    assert len(model_shapes(mgm.read(_bridge()))) == 1


def test_lod_state_and_distances():
    class N:
        def __init__(self, name):
            self.name = name

    assert lod_state([N("21_wall"), N("Scene Root")]) == (2, 1)
    assert lod_state([N("wall"), N("10_house")]) == (1, 0)
    assert lod_state([N("wall")]) == (None, 0)
    d = kind_distances(20.0, 3)
    assert len(d) == 2 and d[0] < d[1]


def _install(tmp_path, group: str = GROUP, texture: bool = False):
    root = tmp_path / "IL-2"
    (root / "data" / "Template").mkdir(parents=True)
    (root / "data" / "Template" / "Xmap_ALL.Group").write_bytes(group.encode("cp1251"))
    files = {"/graphics/blocks/house.mgm": _house(), "/graphics/bridges/br.mgm": _bridge()}
    if texture:
        files["/graphics/blocks/house/textures/skin.dds"] = dds([flat(16, (200, 120, 40, 255))])
    (root / "data" / "Graphics.gtp").write_bytes(synth.gtp(files))
    return root


def _glb(path):
    raw = path.read_bytes()
    (n,) = struct.unpack_from("<I", raw, 12)
    doc = json.loads(raw[20:20 + n])
    (nb,) = struct.unpack_from("<I", raw, 20 + n)
    return doc, raw[28 + n:28 + n + nb]


def _floats(doc, binary, acc_index):
    acc = doc["accessors"][acc_index]
    view = doc["bufferViews"][acc["bufferView"]]
    width = {"VEC2": 2, "VEC3": 3, "VEC4": 4, "SCALAR": 1}[acc["type"]]
    return np.frombuffer(binary, "<f4", acc["count"] * width, view["byteOffset"]).reshape(acc["count"], width)


def _rotate(q, v):
    x, y, z, w = q
    u = np.array([x, y, z])
    return v + 2 * np.cross(u, np.cross(u, v) + w * v)


def _levels(tmp_path, frame, **kw):
    tmp_path.mkdir(parents=True, exist_ok=True)
    src = _source(tmp_path)
    src.root = _install(tmp_path, **{k: v for k, v in kw.items() if k == "texture"})
    src.templates = tpl.find_templates(src.root)
    rec = build(src, tmp_path / "out", max_grid=0, frame=frame, water=False, towns=False, log=lambda s: None,
                **{k: v for k, v in kw.items() if k != "texture"})
    doc, binary = _glb(tmp_path / "out" / "landscape_x.glb")
    return src, rec, doc, binary


def test_objects_placed_where_the_template_says_game_frame(tmp_path):
    src, rec, doc, binary = _levels(tmp_path, "game")
    b = rec["parts"]["buildings"]
    assert b["objects"] == 3 and b["kinds"] == 2 and b["duplicates"] == 1 and b["outside"] == 1
    assert b["notDrawn"] == 1  # the apron's model is not in the archives
    assert b["trianglesFinest"] == 12 * 2 + 12 and b["damagedInTemplates"] == 1
    assert "EXT_mesh_gpu_instancing" in doc["extensionsUsed"]
    house = next(n for n in doc["nodes"] if n["name"] == "props:house")
    ex = house["extras"]
    assert ex["kind"] == "house" and ex["family"] == "buildings" and ex["source"] == "blocks"
    assert ex["levels"] == ["lod0", "lod1"] and ex["triangles"] == [12, 12] and ex["count"] == 2
    assert ex["drawAs"] == "structure" and ex["height"] == pytest.approx(4.0) and len(ex["lodDistances"]) == 1
    assert len(ex["lods"]) == 1 and doc["meshes"][ex["lods"][0]]["name"] == "house lod1"
    att = house["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]
    t = _floats(doc, binary, att["TRANSLATION"])
    r = _floats(doc, binary, att["ROTATION"])
    assert _floats(doc, binary, att["SCALE"]).tolist() == [[1.0, 1.0, 1.0]] * 2
    raw = np.asarray(__import__("test_il2")._terrain(), np.float64)
    # x north 2000 m = row 69 - 40, z east 2500 m = column 50: on the ground's own sample
    i = int(np.argmin(np.hypot(t[:, 0] - 2000, t[:, 2] - 2500)))
    assert t[i].tolist() == pytest.approx([2000.0, raw[29, 50] / 256, 2500.0], abs=1e-3)
    # YOri 90: the front (model x) faces the game's east (+z), its right (model z) the south (-x)
    assert _rotate(r[i], np.array([1.0, 0, 0])) == pytest.approx([0, 0, 1], abs=1e-6)
    assert _rotate(r[i], np.array([0, 0, 1.0])) == pytest.approx([-1, 0, 0], abs=1e-6)
    j = int(np.argmin(np.hypot(t[:, 0] - 1500, t[:, 2] - 1000)))
    assert t[j].tolist() == pytest.approx([1500.0, raw[39, 20] / 256, 1000.0], abs=1e-3)
    assert _rotate(r[j], np.array([1.0, 0, 0])) == pytest.approx([1, 0, 0], abs=1e-6)
    bridge = next(n for n in doc["nodes"] if n["name"] == "props:br")
    assert bridge["extras"]["source"] == "bridges" and bridge["extras"]["levels"] == ["lod0"]
    assert "lodDistances" not in bridge["extras"] and bridge["extras"]["lods"] == []


def test_objects_in_the_enu_frame_sit_on_the_ground(tmp_path):
    src, rec, doc, binary = _levels(tmp_path, "enu")
    house = next(n for n in doc["nodes"] if n["name"] == "props:house")
    att = house["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]
    t = _floats(doc, binary, att["TRANSLATION"])
    r = _floats(doc, binary, att["ROTATION"])
    w, h = rec["heightmap"]["samples"]
    corners = src.corners()
    lat, lon = bilinear_latlon(corners, np.array(2500.0 / ((w - 1) * 50)), np.array(((h - 1) * 50 - 2000.0) / ((h - 1) * 50)))
    east, north = tangent(lat, lon, rec["geo"]["lat0"], rec["geo"]["lon0"])
    raw = np.asarray(__import__("test_il2")._terrain(), np.float64)
    i = int(np.argmin(np.hypot(t[:, 0] - float(east), t[:, 2] + float(north))))
    assert t[i].tolist() == pytest.approx([float(east), raw[29, 50] / 256 - 36.0, -float(north)], abs=0.05)
    # YOri 90 faces the east: +x in the enu frame (within the meridians' convergence over the small map)
    front = _rotate(r[i], np.array([1.0, 0, 0]))
    assert front[0] > 0.999 and abs(front[1]) < 1e-6
    # the ground's own vertex at that sample is where the house stands
    g = doc["nodes"][0]
    assert g["name"] == "ground:landscape_x"
    pos = _floats(doc, binary, doc["meshes"][g["mesh"]]["primitives"][0]["attributes"]["POSITION"])
    k = int(np.argmin(np.hypot(pos[:, 0] - t[i, 0], pos[:, 2] - t[i, 2])))
    assert np.hypot(pos[k, 0] - t[i, 0], pos[k, 2] - t[i, 2]) < 0.05 and pos[k, 1] == pytest.approx(t[i, 1], abs=1e-3)


def test_objects_left_out_and_textured(tmp_path):
    _src, rec, doc, _b = _levels(tmp_path / "a", "game", objects=False)
    assert "buildings" not in rec["parts"] and not any(n["name"].startswith("props:") for n in doc["nodes"])
    assert "extensionsUsed" not in doc or "EXT_mesh_gpu_instancing" not in doc["extensionsUsed"]
    _src, rec, doc, _b = _levels(tmp_path / "b", "game", texture=True)
    house = next(n for n in doc["nodes"] if n["name"] == "props:house")
    prim = doc["meshes"][house["mesh"]]["primitives"][0]
    assert "TEXCOORD_0" in prim["attributes"] and "COLOR_0" in prim["attributes"]
    tex = doc["materials"][prim["material"]]["pbrMetallicRoughness"]["baseColorTexture"]["index"]
    assert doc["samplers"][doc["textures"][tex]["sampler"]]["wrapS"] == 10497  # repeats
    # the bridge names the same texture (found by its name elsewhere under graphics/): one image for both
    assert rec["parts"]["buildings"]["images"] == 1 and len(doc["images"]) == 1
    bridge = next(n for n in doc["nodes"] if n["name"] == "props:br")
    bprim = doc["meshes"][bridge["mesh"]]["primitives"][0]
    assert doc["materials"][bprim["material"]]["pbrMetallicRoughness"]["baseColorTexture"]["index"] == tex


def test_objects_without_their_texture_take_its_colour(tmp_path):
    _src, rec, doc, _b = _levels(tmp_path, "game")
    house = next(n for n in doc["nodes"] if n["name"] == "props:house")
    prim = doc["meshes"][house["mesh"]]["primitives"][0]
    assert "TEXCOORD_0" not in prim["attributes"] and "COLOR_0" in prim["attributes"]
    pbr = doc["materials"][prim["material"]]["pbrMetallicRoughness"]
    assert "baseColorTexture" not in pbr and len(pbr["baseColorFactor"]) == 4
    assert "images" not in doc or not doc["images"]


def test_template_of_another_map_is_not_used(tmp_path):
    far = re.sub(r"XPos = ([\d.]+)", lambda m: f"XPos = {float(m.group(1)) + 90000.0}", GROUP)
    src = _source(tmp_path)
    src.root = _install(tmp_path, group=far)
    src.templates = tpl.find_templates(src.root)
    rec = build(src, tmp_path / "out", max_grid=40, frame="game", water=False, towns=False, log=lambda s: None)
    b = rec["parts"]["buildings"]
    assert b["objects"] == 0 and b["notTheMap"][0]["template"] == "Xmap_ALL.Group"


def test_yaw_quaternions_turn_about_up():
    q = yaw_quaternions(np.array([np.pi / 2]))[0]
    assert _rotate(q, np.array([1.0, 0, 0])) == pytest.approx([0, 0, -1], abs=1e-9)
