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
from heat3d_ext_il2.levelobjects import (LOD_FOCAL_PX, ObjectModels, dds_side, kind_distances, lod_distances,
                                         lod_errors, lod_file_name, yaw_quaternions)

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


def _model(*nodes) -> bytes:
    """A model of boxes: (node name, centre, size)."""
    root = synth_mgm.Node("Scene Root")
    for name, c, size in nodes:
        synth_mgm.Node(name, root).mesh = _box(c, size)
    return synth_mgm.build(root, [])


def _dome() -> bytes:
    """A half sphere of 800 triangles: enough to simplify."""
    root = synth_mgm.Node("Scene Root")
    n = synth_mgm.Node("00dome", root)
    th, ph = np.meshgrid(np.linspace(0, np.pi / 2, 11), np.linspace(0, 2 * np.pi, 41), indexing="ij")
    v = np.stack([np.cos(ph) * np.sin(th), np.cos(th), np.sin(ph) * np.sin(th)], -1).reshape(-1, 3) * 5
    r, c = np.meshgrid(np.arange(10), np.arange(40), indexing="ij")
    a = (r * 41 + c).ravel()
    f = np.concatenate([np.stack([a, a + 1, a + 41], 1), np.stack([a + 1, a + 42, a + 41], 1)])
    n.mesh = (v, f)
    return synth_mgm.build(root, [])


HOUSE_TXT = (b"lod_error1=3\t//reference sphere size (when it will be less than 13 pixels on screen - LOD will be shown)"
             b"\r\nlod_error2=10\r\n")


def _files(texture: bool = False) -> tuple[dict, dict]:
    """An install's object models as the game files them: the finest `<name>.mgm`, its coarser `10<name>.mgm`, its
    ruin `01<name>.mgm` (never drawn), its `.txt`. The house's node names carry digits of a destroyed state (`21`),
    as some of the game's town blocks do: they are drawn all the same."""
    files = {"/graphics/blocks/house.mgm": _model(("00_body", (0, 2, 0), (10, 4, 6)),
                                                   ("21_detail", (0, 4.5, 0), (2, 1, 2)),
                                                   ("00_smoke", (0, 8, 0), (1, 1, 1))),
             "/graphics/blocks/10house.mgm": _model(("10_body", (0, 2, 0), (10, 4, 6))),
             "/graphics/blocks/01house.mgm": _model(("01_ruin", (0, 0.5, 0), (10, 1, 6))),
             "/graphics/blocks/house.txt": HOUSE_TXT,
             "/graphics/bridges/br.mgm": _model(("Bridge", (0, 1, 0), (40, 2, 8))),
             "/graphics/buildings/dome.mgm": _dome()}
    loc = {}
    if texture:
        loc["/graphics/blocks/textures/skin.dds"] = dds([flat(16, (200, 120, 40, 255))])
        loc["/graphics/blocks/textures/skin_su.dds"] = dds([flat(16, (40, 160, 40, 255))])
    return files, loc


class _Bytes:
    """An archive entry stand-in."""

    def __init__(self, data: bytes, name: str = ""):
        self.data = data
        self.name = name

    def read(self, limit=None):
        return self.data if limit is None else self.data[:limit]


def _entries(*dicts) -> dict:
    return {k.strip("/"): _Bytes(v, k) for d in dicts for k, v in d.items()}


def test_lod_files_and_distances():
    assert lod_file_name("10village") == (1, 0, "village") and lod_file_name("21x") == (2, 1, "x")
    assert lod_file_name("village") is None and lod_file_name("10") is None
    assert lod_errors(HOUSE_TXT.decode()) == {1: 3.0, 2: 10.0}
    d = lod_distances({1: 3.0, 2: 10.0}, [0, 1, 2], 20.0)
    assert d == [pytest.approx(3 * LOD_FOCAL_PX / 13, abs=0.01), pytest.approx(10 * LOD_FOCAL_PX / 13, abs=0.01)]
    assert lod_distances({}, [0, 1], 20.0) == kind_distances(20.0, 2)
    assert dds_side(dds([flat(32, (0, 0, 0, 255))])[:32]) == 32


def test_model_chain_from_its_level_files():
    files, _ = _files()
    om = ObjectModels(None, textured=False, entries=_entries(files))
    shapes, names, dists = om.chain("graphics/blocks/house.mgm")
    # the finest file whole (its `21` node too), the smoke left out; then the coarser file; the ruin never
    assert names == ["lod0", "lod1"] and [sum(len(p.f) for p in s) for s in shapes] == [24, 12]
    assert dists == [pytest.approx(3 * LOD_FOCAL_PX / 13, abs=0.01)]
    v = np.concatenate([p.v for p in shapes[0]])
    assert v.min(0).tolist() == pytest.approx([-5, 0, -3]) and v.max(0).tolist() == pytest.approx([5, 5, 3])
    # faces counter-clockwise from outside: the top's normal points up
    for p in shapes[0]:
        tri = p.v[p.f]
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        top = tri[:, :, 1].min(1) >= tri[:, :, 1].max() - 1e-4
        assert top.sum() == 2 and (n[top][:, 1] > 0).all()
    # one shape of 12 triangles: nothing worth simplifying
    assert om.chain("graphics/bridges/br.mgm")[1] == ["lod0"]
    # one shape of 800: a simplified level, coloured per vertex, with a distance
    shapes, names, dists = om.chain("graphics/buildings/dome.mgm")
    assert names == ["lod0", "simplified"] and len(dists) == 1
    t = [sum(len(p.f) for p in s) for s in shapes]
    assert t[0] == 800 and t[1] <= 0.4 * 800 and shapes[1][0].colour.shape == (len(shapes[1][0].v), 3)
    assert om.chain("graphics/blocks/nothing.mgm") == ([], [], None) and om.missing == ["graphics/blocks/nothing.mgm"]


def test_a_winter_map_draws_the_plain_texture():
    files, loc = _files(texture=True)
    for winter, rgb in ((False, (40, 160, 40)), (True, (200, 120, 40))):
        om = ObjectModels(None, entries=_entries(files, loc), winter=winter)
        shapes, _n, _d = om.chain("graphics/blocks/house.mgm")
        _key, img, alpha = om.image("graphics/blocks/house.mgm", shapes[0][0].slot)
        assert img[0, 0, :3].tolist() == list(rgb) and alpha == "OPAQUE"


def _install(tmp_path, group: str = GROUP, texture: bool = False):
    root = tmp_path / "IL-2"
    (root / "data" / "Template").mkdir(parents=True)
    (root / "data" / "Template" / "Xmap_ALL.Group").write_bytes(group.encode("cp1251"))
    files, loc = _files(texture)
    (root / "data" / "Graphics.gtp").write_bytes(synth.gtp(files))
    if loc:  # the object textures are in the locations archives
        (root / "data" / "Locations3.gtp").write_bytes(synth.gtp(loc))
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


def _bytes(doc, binary, acc_index):
    acc = doc["accessors"][acc_index]
    view = doc["bufferViews"][acc["bufferView"]]
    return np.frombuffer(binary, np.uint8, acc["count"] * 4, view["byteOffset"]).reshape(acc["count"], 4)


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
    assert b["trianglesFinest"] == 24 * 2 + 12 and b["damagedInTemplates"] == 1 and b["lodChains"] == 1
    assert "EXT_mesh_gpu_instancing" in doc["extensionsUsed"]
    house = next(n for n in doc["nodes"] if n["name"] == "props:house")
    ex = house["extras"]
    assert ex["kind"] == "house" and ex["family"] == "buildings" and ex["source"] == "blocks"
    assert ex["levels"] == ["lod0", "lod1"] and ex["triangles"] == [24, 12] and ex["count"] == 2
    assert ex["drawAs"] == "structure" and ex["height"] == pytest.approx(5.0)
    assert ex["lodDistances"] == [pytest.approx(3 * LOD_FOCAL_PX / 13, abs=0.01)]  # the game's lod_error1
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
    # a bridge's YOri (45) is the heading of its span, model x (as the blocks' front): north-east
    rb = _floats(doc, binary, bridge["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]["ROTATION"])[0]
    assert _rotate(rb, np.array([1.0, 0, 0])) == pytest.approx([0.5 ** 0.5, 0, 0.5 ** 0.5], abs=1e-6)
    assert _rotate(rb, np.array([0, 1.0, 0])) == pytest.approx([0, 1, 0], abs=1e-6)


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
    # the house is drawn in the summer copy beside its texture (graphics/blocks/textures/, a locations archive)
    col = _bytes(doc, _b, prim["attributes"]["COLOR_0"])
    assert col[0, :3].tolist() == pytest.approx([5, 89, 5], abs=3)  # (40, 160, 40) sRGB, as linear bytes
    # the bridge names the same texture, found by its name under graphics/ (no summer copy beside it there)
    assert rec["parts"]["buildings"]["images"] == 2 and len(doc["images"]) == 2
    bridge = next(n for n in doc["nodes"] if n["name"] == "props:br")
    bprim = doc["meshes"][bridge["mesh"]]["primitives"][0]
    assert "baseColorTexture" in doc["materials"][bprim["material"]]["pbrMetallicRoughness"]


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


# --- nodes stored in the model's frame (town blocks, houses, bridges) ------------------------------------------------

#: The game's root axis turn: its Z-up node frame to the model's Y-up frame (row vectors).
_AXES = np.array([[0, 0, -1, 0], [-1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 0, 1]], float)


def _bounds(v) -> list:
    v = np.asarray(v, float)
    return [*v.max(0), *v.min(0)]


def _block(anim_key=None):
    """A town block as the game stores one: the root's axis turn, a house whose vertices are in the model's frame
    already (its pivot written in the Z-up node frame: 135 m along node x is 135 m along model -z), a shed in its
    own frame and a node without a box (drawn through the matrices, as before boxes were read)."""
    root = synth_mgm.Node("Scene Root", local=_AXES.copy())
    house = synth_mgm.Node("00n5City12_12", root, local=synth_mgm.mat((135.0, -8.0, 0.0)))
    hv, hf = _box((8.0, 2.5, -135.0), (6.0, 5.0, 10.0))
    house.mesh, house.box = (hv, hf), _bounds(hv)
    shed = synth_mgm.Node("00shed", root, local=synth_mgm.mat((0.0, 20.0, 0.0)))
    sv, sf = _box((0.0, 0.0, 1.5), (4.0, 2.0, 3.0))  # its own frame: z up
    shed.mesh = (sv, sf)
    shed.box = _bounds((np.c_[sv, np.ones(8)] @ shed.local @ _AXES)[:, :3])
    old = synth_mgm.Node("00old", root)
    old.mesh = _box((0.0, 0.0, 1.0), (2.0, 2.0, 2.0))
    anims = [] if anim_key is None else [(5, [(house, [(0.0, True, anim_key, (0, 0, 0, 1), (1, 1, 1))])])]
    return synth_mgm.build(root, anims), hv, sv


def test_nodes_stored_in_the_model_frame_are_drawn_as_stored():
    from heat3d_ext_il2 import mgm
    from heat3d_ext_il2.levelobjects import model_shape

    data, hv, sv = _block()
    m = mgm.read(data)
    by = {n.name: n for n in m.nodes}
    assert by["00n5City12_12"].box == pytest.approx(tuple(_bounds(hv)))
    world = mgm.world_matrices(m)
    cache: dict = {}
    stored = {k: mgm.node_mesh(m, by[k], cache, offset=False)[0] for k in ("00n5City12_12", "00shed", "00old")}
    assert mgm.in_model_frame(by["00n5City12_12"], stored["00n5City12_12"], world[id(by["00n5City12_12"])])
    assert not mgm.in_model_frame(by["00shed"], stored["00shed"], world[id(by["00shed"])])
    assert not mgm.in_model_frame(by["00old"], stored["00old"], world[id(by["00old"])])  # no box
    prims = dict(zip([n.name for n in m.nodes if n.chunk is not None and n.ni], model_shape(m)))
    house, shed, old = prims["00n5City12_12"], prims["00shed"], prims["00old"]
    # the house as stored: upright on the ground, 135 m along -z; through the matrices as well it would lie on its
    # side 135 m below the ground
    assert np.asarray(house.v, float).min(0) == pytest.approx([5.0, 0.0, -140.0], abs=1e-5)
    assert np.asarray(house.v, float).max(0) == pytest.approx([11.0, 5.0, -130.0], abs=1e-5)
    wrong = (np.c_[hv, np.ones(8)] @ world[id(by["00n5City12_12"])])[:, :3]
    assert wrong[:, 1].min() < -100
    # the shed through its matrices: 4 x 3 x 2 m, standing (z up in its frame is y up in the model's), 20 m along -x
    assert np.asarray(shed.v, float).min(0) == pytest.approx([-21.0, 0.0, -2.0], abs=1e-5)
    assert np.asarray(shed.v, float).max(0) == pytest.approx([-19.0, 3.0, 2.0], abs=1e-5)
    assert np.asarray(old.v, float).min(0) == pytest.approx([-1.0, 0.0, -1.0], abs=1e-5)


def test_a_posed_node_stored_in_the_model_frame_moves_by_its_pose_only():
    from heat3d_ext_il2 import mgm
    from heat3d_ext_il2.levelobjects import model_shape

    # a key 1 m along the node's z (its up): the house rises 1 m, nothing else changes
    data, hv, _ = _block(anim_key=(0.0, 0.0, 1.0))
    m = mgm.read(data)
    house = dict(zip([n.name for n in m.nodes if n.chunk is not None and n.ni], model_shape(m)))["00n5City12_12"]
    assert np.asarray(house.v, float).min(0) == pytest.approx([5.0, 1.0, -140.0], abs=1e-4)
    assert np.asarray(house.v, float).max(0) == pytest.approx([11.0, 6.0, -130.0], abs=1e-4)


def test_a_chunk_of_more_than_65535_vertices_has_32_bit_indices():
    from heat3d_ext_il2 import mgm

    root = synth_mgm.Node("Scene Root")
    n = synth_mgm.Node("00big", root)
    k = 70_000
    v = np.c_[np.arange(k) * 0.01, np.zeros(k), np.zeros(k)]
    v[k - 1] = (0.0, 9.0, 0.0)
    f = np.array([[0, 1, 2], [k - 3, k - 2, k - 1], [k - 1, 0, 1]])
    n.mesh = (v, f)
    m = mgm.read(synth_mgm.build(root, []))
    assert mgm.index_size(m.chunks[0]) == 4
    got, faces = mgm.node_mesh(m, next(x for x in m.nodes if x.name == "00big"), {})
    assert len(faces) == 3
    assert got[faces].reshape(-1, 3) == pytest.approx(v[f].reshape(-1, 3), abs=1e-3)
    assert got[:, 1].max() == pytest.approx(9.0)


def _tower() -> tuple[bytes, np.ndarray]:
    """A building as the game stores one: the root's axis turn (a quarter pitch, Z-up to Y-up), a tower whose node
    matrix has its own yaw (30 degrees) and pivot but whose vertices are in the model's frame already, with a
    chimney at its front (model +x), and an annex at its back stored in its own Z-up frame."""
    root = synth_mgm.Node("Scene Root", local=_AXES.copy())
    a = np.radians(30.0)
    yaw = np.array([[np.cos(a), np.sin(a), 0], [-np.sin(a), np.cos(a), 0], [0, 0, 1]])
    tower = synth_mgm.Node("00tower", root, local=synth_mgm.mat((20.0, -5.0, 0.0), yaw))
    bv, bf = _box((0.0, 2.0, 0.0), (10.0, 4.0, 6.0))
    cv, cf = _box((4.0, 5.0, 0.0), (1.0, 2.0, 1.0))
    tv = np.concatenate([bv, cv])
    tower.mesh, tower.box = (tv, np.concatenate([bf, cf + len(bv)])), _bounds(tv)
    annex = synth_mgm.Node("00annex", root, local=synth_mgm.mat((0.0, 7.0, 0.0)))
    av, af = _box((0.0, 0.0, 1.0), (2.0, 2.0, 2.0))  # its own frame: z up; 7 m along node y is model -x
    annex.mesh = (av, af)
    annex.box = _bounds((np.c_[av, np.ones(8)] @ annex.local @ _AXES)[:, :3])
    return synth_mgm.build(root, []), tv


TOWER_GROUP = r"""Group
{
  Block
  {
    XPos = 2000.0;
    YPos = 66.068;
    ZPos = 2500.0;
    XOri = 0.00;
    YOri = 60.00;
    ZOri = 0.00;
    Model = "graphics\blocks\tower.mgm";
  }
}
"""


def test_a_building_with_yaw_and_pitch_in_its_matrices_stands_upright_at_its_heading(tmp_path):
    """The whole way, file to placed instance, for a model built like the game's (root axis turn, node matrices
    with their own yaw): upright on the ground, its front at the template's YOri. 0.12.0-0.12.2 laid such models on
    their side; the earlier placement test's models had an identity root, where both ways of storing agree."""
    data, _tv = _tower()
    src = _source(tmp_path)
    src.root = _install(tmp_path, group=TOWER_GROUP)
    files, _loc = _files()
    files["/graphics/blocks/tower.mgm"] = data
    (src.root / "data" / "Graphics.gtp").write_bytes(synth.gtp(files))
    src.templates = tpl.find_templates(src.root)
    build(src, tmp_path / "out", max_grid=0, frame="game", water=False, towns=False, log=lambda s: None)
    doc, binary = _glb(tmp_path / "out" / "landscape_x.glb")
    node = next(n for n in doc["nodes"] if n["name"] == "props:tower")
    v = np.concatenate([_floats(doc, binary, p["attributes"]["POSITION"])
                        for p in doc["meshes"][node["mesh"]]["primitives"]]).astype(np.float64)
    # in the model's frame: 10 m long along x, 6 m high with the chimney, the annex behind (x -8..-6), 2 m high
    assert v.min(0) == pytest.approx([-8.0, 0.0, -3.0], abs=1e-4)
    assert v.max(0) == pytest.approx([5.0, 6.0, 3.0], abs=1e-4)
    annex = v[:, 0] < -5.5
    assert v[annex].min(0) == pytest.approx([-8.0, 0.0, -1.0], abs=1e-4)
    assert v[annex].max(0) == pytest.approx([-6.0, 2.0, 1.0], abs=1e-4)
    att = node["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]
    t = _floats(doc, binary, att["TRANSLATION"])[0].astype(np.float64)
    q = _floats(doc, binary, att["ROTATION"])[0].astype(np.float64)
    world = np.array([_rotate(q, p) for p in v]) + t
    ground = np.asarray(__import__("test_il2")._terrain(), np.float64)[29, 50] / 256
    # upright: from the ground up 6 m (lying on its side it would span its 10 m length or 6 m width in height)
    assert world[:, 1].min() == pytest.approx(ground, abs=1e-3)
    assert world[:, 1].max() == pytest.approx(ground + 6.0, abs=1e-3)
    # heading: the chimney (the front) 60 degrees from the game's north (+x) towards its east (+z), the annex behind
    centre = world[~annex].mean(0)
    front = world[v[:, 1] > 4.5].mean(0) - centre
    back = world[annex].mean(0) - centre
    want = np.array([np.cos(np.radians(60.0)), np.sin(np.radians(60.0))])
    assert front[[0, 2]] / np.hypot(*front[[0, 2]]) == pytest.approx(want, abs=1e-4)
    assert back[[0, 2]] / np.hypot(*back[[0, 2]]) == pytest.approx(-want, abs=1e-4)
