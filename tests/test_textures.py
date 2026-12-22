"""Base colours: DDS reading at the size asked for, a unit's materials and images in its pack file, and a map's ground
colour from its tile map, all on built files (no game file)."""

from __future__ import annotations

import io
import json
import struct

import numpy as np
from PIL import Image

import synth
import synth_mgm
from heat3d_ext_il2 import groundtex, models
from heat3d_ext_il2.gtp import read_table
from heat3d_ext_il2.level import build
from heat3d_ext_il2.modelpack import UNIT_VERSION, Pack, write_unit_glb
from heat3d_ext_il2.textures import Materials, TextureIndex, cut_out, decode_dds, normal_rgb


def dds(levels: list) -> bytes:
    """An uncompressed 32-bit DDS of the given mip levels (RGBA uint8 arrays, largest first)."""
    h, w = levels[0].shape[:2]
    pf = struct.pack("<II4sI4I", 32, 0x41, b"\0\0\0\0", 32, 0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000)
    head = struct.pack("<7I", 124, 0x2100F, h, w, w * 4, 0, len(levels)) + b"\0" * 44 + pf
    head += struct.pack("<4I", 0x401008, 0, 0, 0) + b"\0" * 4
    body = b"".join(np.ascontiguousarray(lv[..., [2, 1, 0, 3]]).tobytes() for lv in levels)
    return b"DDS " + head + body


def flat(size: int, rgba) -> np.ndarray:
    return np.tile(np.array(rgba, np.uint8), (size, size, 1))


def test_dds_read_at_its_mip_level_that_fits():
    data = dds([flat(64, (255, 0, 0, 255)), flat(32, (0, 255, 0, 255)), flat(16, (0, 0, 255, 255))])
    assert decode_dds(data, 64)[0, 0].tolist() == [255, 0, 0, 255]
    small = decode_dds(data, 40)
    assert small.shape == (32, 32, 4) and small[0, 0].tolist() == [0, 255, 0, 255]
    assert decode_dds(data, 16)[0, 0].tolist() == [0, 0, 255, 255]


def test_cut_out_alpha_versus_shine():
    shine = flat(8, (90, 90, 90, 70))
    holes = flat(8, (90, 90, 90, 255))
    holes[:4, :, 3] = 0
    assert not cut_out(shine) and cut_out(holes)


def test_materials_resolve_the_units_own_texture_first_and_the_summer_copy(tmp_path):
    files = {"/graphics/planes/test/textures/skin.dds": dds([flat(8, (200, 10, 10, 60))]),
             "/graphics/textures/common/skin.dds": dds([flat(8, (10, 200, 10, 255))]),
             "/graphics/vehicles/tank/textures/tank.dds": dds([flat(8, (250, 250, 250, 255))]),
             "/graphics/vehicles/tank/textures/tank_su.dds": dds([flat(8, (40, 80, 30, 255))])}
    (tmp_path / "Graphics1.gtp").write_bytes(synth.gtp(files))
    idx = TextureIndex({e.name.strip("/"): e for e in read_table(tmp_path / "Graphics1.gtp")})
    m = Materials("planes", "test", idx)
    k = m.slot("Specular", ["Skin.tga", "normal.bmp"])
    glass = m.slot("CanopyGlass", ["Missing_G.tga"])
    assert m.slot("Specular", ["skin.tga"]) == k
    got = m.resolve(k)
    assert got.textured and got.image[0, 0, :3].tolist() == [200, 10, 10] and got.alpha == "OPAQUE"
    assert not m.resolve(glass).textured and m.items[glass].kind == "glass"
    t = Materials("vehicles", "tank", idx)
    s = t.resolve(t.slot("Specular", ["tank.tga"]))
    assert s.kind == "paint" and s.image[0, 0, :3].tolist() == [40, 80, 30]


def _glb(path):
    raw = path.read_bytes()
    (n,) = struct.unpack_from("<I", raw, 12)
    return json.loads(raw[20:20 + n])


def test_a_unit_is_written_with_its_texture_uvs_and_colours(tmp_path):
    files = {"/graphics/planes/test/test.mgm": synth_mgm.plane(), "/graphics/planes/test/test.txt": synth_mgm.plane_txt(),
             "/graphics/planes/test/textures/skin.dds": dds([flat(16, (180, 160, 20, 90))])}
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "Planes.gtp").write_bytes(synth.gtp(files))
    u = models.scan(tmp_path)["planes/test"]
    pack = Pack(tmp_path / "pack", "il2", "test", "heat3d-ext-il2 test")
    e = models.build_unit(u, pack, "Test 1", "fighter", [], {})
    g = _glb(tmp_path / "pack" / e["file"])
    assert g["asset"]["extras"]["version"] == UNIT_VERSION and e["unitVersion"] == UNIT_VERSION
    # the base colour, and on lod0 the metal/roughness from its alpha (shine 90: roughness 1 - 90/255)
    assert len(g["images"]) == 2 and all(i["mimeType"] == "image/jpeg" for i in g["images"])
    assert g["samplers"][0]["wrapS"] == 10497
    mat = g["materials"][0]
    assert mat["pbrMetallicRoughness"]["baseColorTexture"]["index"] == 0 and "alphaMode" not in mat
    hull = next(n for n in g["nodes"] if n["name"] == "hull")
    prim = g["meshes"][hull["mesh"]]["primitives"][0]
    assert {"POSITION", "TEXCOORD_0", "COLOR_0"} <= set(prim["attributes"]) and prim["material"] == 0
    col = g["accessors"][prim["attributes"]["COLOR_0"]]
    assert col["componentType"] == 5121 and col["normalized"] and col["type"] == "VEC4"
    # the hit regions stay positions only
    dm = [n for n in g["nodes"] if n["name"].startswith("dm:") and "mesh" in n]
    assert dm and all(set(g["meshes"][n["mesh"]]["primitives"][0]["attributes"]) == {"POSITION"} for n in dm)
    # an install without the texture: the same parts, in a colour only
    plain = Pack(tmp_path / "plain", "il2", "test", "heat3d-ext-il2 test")
    e2 = models.build_unit(u, plain, "Test 1", "fighter", [], {}, textured=False)
    assert e2["parts"] == e["parts"] and e2["tris"] == e["tris"]
    assert "materials" not in _glb(tmp_path / "plain" / e2["file"])


def _bmp(rgb: np.ndarray) -> bytes:
    out = io.BytesIO()
    Image.fromarray(rgb).save(out, format="BMP")
    return out.getvalue()


TINI = r'''texture_map="graphics\LANDSCAPE_X\texturemap.bmp"
far_forest_color="graphics\LANDSCAPE_X\LandTexturesQuality\forest_color.dds"
[textures_color]
	Color="001 000 150","graphics\LANDSCAPE_X\LandTexturesQuality\a.dds"
	Color="002 000 150","graphics\LANDSCAPE_X\LandTexturesQuality\b.dds"
[end]
'''


def _ground_files():
    keys = np.zeros((2, 3, 3), np.uint8)
    keys[..., 2] = 150
    keys[..., 0] = 1
    keys[0, 2, 0] = 2  # the north-east tile is b
    return {"/graphics/landscape_x/textures.tini": TINI.encode(),
            "/graphics/landscape_x/texturemap.bmp": _bmp(keys),
            "/graphics/landscape_x/landtexturesquality/a.dds": dds([flat(16, (40, 50, 20, 255))]),
            "/graphics/landscape_x/landtexturesquality/b.dds": dds([flat(16, (60, 40, 30, 255))]),
            "/graphics/landscape_x/landtexturesquality/forest_color.dds": dds([flat(4, (20, 30, 10, 255))])}


def test_ground_image_from_the_tile_map(tmp_path):
    (tmp_path / "Maps.gtp").write_bytes(synth.gtp(_ground_files()))
    files = {e.name: e for e in read_table(tmp_path / "Maps.gtp")}
    img, info = groundtex.ground_image(TINI, files, max_side=48)
    k = info["tilePixels"]
    assert info["tiles"] == [3, 2] and img.shape == (2 * k, 3 * k, 3) and info["missingTiles"] == 0
    # row 0 is north, column 0 west; the tiles brightened as the game shows them
    assert img[1, 1].tolist() == [80, 100, 40] and img[1, 2 * k + 1].tolist() == [120, 80, 60]
    forest = synth.wtr(np.full((2, 2), 2, np.uint8))
    dark, info2 = groundtex.ground_image(TINI, files, forest=forest, max_side=48)
    assert "blocks" in info2["forest"] and dark.mean() < img.mean()


def test_ground_colour_keys_written_as_nine_digits():
    # some maps write the key without spaces ("001000150"), and indented or not
    spec = groundtex.parse(TINI.replace('"001 000 150"', '"001000150"').replace('	Color="002 000 150"',
                                                                                 'Color="002100250"'))
    assert spec["colors"] == {(1, 0, 150): "/graphics/landscape_x/landtexturesquality/a.dds",
                              (2, 100, 250): "/graphics/landscape_x/landtexturesquality/b.dds"}


def test_snow_is_brightened_less_and_keeps_its_shading():
    summer = np.full((40, 40, 3), (60, 55, 30), np.uint8)
    assert groundtex.brighten_gain(summer) == groundtex.BRIGHTEN
    snow = np.full((40, 40, 3), (170, 168, 160), np.uint8)
    snow[:20] = (150, 148, 140)
    g = groundtex.brighten_gain(snow)
    assert g < groundtex.BRIGHTEN and 170 * g <= groundtex.BRIGHT_TOP + 0.5 and 150 * g < 170 * g < 255


def test_a_map_is_written_with_its_ground_colour(tmp_path):
    import test_il2

    src = test_il2._source(tmp_path)
    extra = tmp_path / "Maps2.gtp"
    extra.write_bytes(synth.gtp(_ground_files()))
    files = {e.name: e for e in read_table(extra)}
    src.tini, src.files = files["/graphics/landscape_x/textures.tini"], files
    rec = build(src, tmp_path / "out", max_grid=40, log=lambda s: None)
    assert rec["parts"]["ground"]["texture"]["tileTextures"] == 2
    g = _glb(tmp_path / "out" / "landscape_x.glb")
    ground = g["meshes"][0]["primitives"][0]
    assert "TEXCOORD_0" in ground["attributes"] and g["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"]
    assert "baseColorTexture" not in g["materials"][1]["pbrMetallicRoughness"]  # the water keeps its colour
    plain = build(src, tmp_path / "plain", max_grid=40, textures=False, log=lambda s: None)
    assert "texture" not in plain["parts"]["ground"]


# ---- normal and metal/roughness maps, summer and winter looks --------------------------------------------------------
def test_bump_map_green_flipped_and_alpha_layouts():
    n = normal_rgb(flat(2, (128, 60, 250, 255))).astype(np.float32) / 127.5 - 1
    assert abs(n[0, 0, 0]) < 0.01 and abs(n[0, 0, 1] - (1 - 60 / 127.5)) < 0.01  # green points down in the game's map
    assert abs(np.linalg.norm(n[0, 0]) - 1) < 0.02
    ag = normal_rgb(flat(2, (0, 128, 0, 200))).astype(np.float32) / 127.5 - 1  # red empty: x in alpha
    assert abs(ag[0, 0, 0] - (200 / 127.5 - 1)) < 0.01


def _install(tmp_path):
    files = {"/graphics/vehicles/tank/textures/tank.dds": dds([flat(16, (250, 250, 250, 40))]),
             "/graphics/vehicles/tank/textures/tank_su.dds": dds([flat(16, (40, 80, 30, 40))]),
             "/graphics/vehicles/tank/textures/tank_b.dds": dds([flat(16, (128, 60, 250, 255))]),
             "/graphics/vehicles/tank/textures/plain.dds": dds([flat(16, (90, 90, 90, 255))])}
    (tmp_path / "Graphics1.gtp").write_bytes(synth.gtp(files))
    return TextureIndex({e.name.strip("/"): e for e in read_table(tmp_path / "Graphics1.gtp")})


def test_material_maps_and_winter_look(tmp_path):
    t = Materials("vehicles", "tank", _install(tmp_path))
    k = t.slot("BumpChrome", ["tank.tga", "Tank_B.tga"])
    flat_k = t.slot("Specular", ["plain.tga", "normal.bmp"])
    normal, mr = t.maps(k)
    assert normal is not None and normal.shape[2] == 3 and normal[0, 0, 1] > 128  # flipped to +Y up
    assert mr[0, 0].tolist() == [255, 255 - 40, 0]  # no occlusion, roughness 1 - shine, no metal
    assert t.maps(flat_k) == (None, None)  # no bump map, and no shine (alpha all 255): the factors stand
    assert t.items[k].winter is not None and t.winter_image(k)[0, 0, :3].tolist() == [250, 250, 250]
    assert t.resolve(k).image[0, 0, :3].tolist() == [40, 80, 30]  # drawn in summer


def test_unit_file_maps_on_lod0_and_summer_winter_variants(tmp_path):
    t = Materials("vehicles", "tank", _install(tmp_path))
    k = t.slot("BumpChrome", ["tank.tga", "tank_b.tga"])
    v = np.array([[0, 0, 0, 0, 0, k], [1, 0, 0, 1, 0, k], [0, 1, 0, 0, 1, k]], np.float64)
    f = np.array([[0, 1, 2]])
    root = {"unit": "tank"}
    write_unit_glb(tmp_path / "t.glb", [{"hull": (v, f)}] * 3, {}, {}, root, {"version": UNIT_VERSION}, None, t)
    g = _glb(tmp_path / "t.glb")
    assert g["extensionsUsed"] == ["KHR_materials_variants"]
    names = [x["name"] for x in g["extensions"]["KHR_materials_variants"]["variants"]]
    assert names == ["summer", "winter"] and g["extensions"]["KHR_materials_variants"]["variants"][0]["extras"]["default"]
    assert root["variants"][1] == {"name": "winter", "env": "winter"}
    lods = {n["name"]: n for n in g["nodes"] if n["name"].startswith("lod")}

    def prim(lod):
        return g["meshes"][g["nodes"][lods[lod]["children"][0]]["mesh"]]["primitives"][0]

    near, far = prim("lod0"), prim("lod2")
    m0 = g["materials"][near["material"]]
    assert "normalTexture" in m0 and "metallicRoughnessTexture" in m0["pbrMetallicRoughness"]
    assert "normalTexture" not in g["materials"][far["material"]]
    maps = near["extensions"]["KHR_materials_variants"]["mappings"]
    assert maps[0] == {"material": near["material"], "variants": [0]} and maps[1]["variants"] == [1]
    winter = g["materials"][maps[1]["material"]]
    assert winter["pbrMetallicRoughness"]["baseColorTexture"]["index"] != m0["pbrMetallicRoughness"]["baseColorTexture"]["index"]
    assert winter["normalTexture"] == m0["normalTexture"]  # the same surface, another paint
    assert "extensions" in far  # the far levels switch paint too


def test_shrinking_keeps_colour_where_alpha_is_zero():
    # A diffuse keeps its shine in alpha (data, not opacity): Pillow alone would weight the colour by it.
    from heat3d_ext_il2 import textures

    rgba = np.zeros((64, 64, 4), np.uint8)
    rgba[..., 0], rgba[..., 1], rgba[..., 2] = 200, 120, 40
    dds = io.BytesIO()
    Image.fromarray(rgba).save(dds, format="DDS")
    for small, side in ((textures.decode_dds(dds.getvalue(), 16), 16), (textures.halve(rgba), 32)):
        assert small.shape == (side, side, 4) and small[..., 3].max() == 0
        assert np.abs(small[..., :3].astype(int) - [200, 120, 40]).max() <= 1
