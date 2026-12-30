"""Forests: woods.wds, the tree models, forest_map.wtr's partly-forest blocks and the trees in a level (synthetic)."""
import struct

import numpy as np
import pytest

import synth
from heat3d_ext_il2 import forest as fo
from heat3d_ext_il2.gtp import read_table
from heat3d_ext_il2.hini import parse_hini
from heat3d_ext_il2.install import MapSource
from heat3d_ext_il2.level import build
from test_buildings import _floats, _glb
from test_il2 import _terrain

_TREE = np.dtype([("u", "<f4"), ("v", "<f4"), ("turn", "<f4"), ("scale", "<f4"), ("model", "<u2")])


def wds(layout: np.ndarray, sets: list[tuple[str, list[str], np.ndarray]]) -> bytes:
    """A woods.wds: the layout (rows x cols set numbers), then each set (name, model files, trees)."""
    rows, cols = layout.shape
    out = bytearray(b"C:\\layout.bmp".ljust(260, b"\0"))
    out += b"\0" + struct.pack("<HH", rows, 0) + layout.astype(np.uint8).tobytes()
    out += struct.pack("<I", len(sets))
    for k, (name, models, trees) in enumerate(sets):
        s = bytearray(fo.SET_STRIDE)
        s[0:len(name)] = name.encode()
        s[96:96 + 13] = b"trees_setA.tga"[:13]
        s[224:224 + 11] = b"foliage.DDS"
        for i, m in enumerate(models):
            e = 290 + i * 44
            s[e:e + 8] = struct.pack("<ff", 10.0, 15.0)
            s[e + 9:e + 9 + len(m)] = m.encode()
        s[642] = len(models)
        s[-2:] = struct.pack("<H", len(sets[0][2]) if k == len(sets) - 1 else 1234)  # group 0's count
        out += s
    for k, (_n, _m, trees) in enumerate(sets):
        if k:
            out += struct.pack("<H", len(trees))
        out += trees.astype(_TREE).tobytes()
    return bytes(out)


def trees(points) -> np.ndarray:
    a = np.zeros(len(points), _TREE)
    for i, (u, v, turn, scale, model) in enumerate(points):
        a[i] = (u, v, turn, scale, model)
    return a


def trk(height=10.0) -> bytes:
    """A trunk: one upright triangle pair 1 m wide, `height` tall."""
    v = np.zeros((4, 12), np.float32)
    v[:, 0:3] = [[-0.5, 0, 0], [0.5, 0, 0], [0.5, height, 0], [-0.5, height, 0]]
    v[:, 10:12] = [[0, 1], [1, 1], [1, 0], [0, 0]]
    f = np.array([0, 1, 2, 0, 2, 3], "<u2")
    return struct.pack("<I", 4) + v.tobytes() + struct.pack("<I", len(f)) + f.tobytes()


def trf(centre_y=8.0) -> bytes:
    """One leaf card 4 m square around (0, centre_y, 0)."""
    v = np.zeros((4, 17), np.float32)
    v[:, 0:2] = [[-2, -2], [2, -2], [2, 2], [-2, 2]]
    v[:, 4:7] = [0, centre_y, 0]
    v[:, 15:17] = [[0.1, 0.6], [0.4, 0.6], [0.4, 0.9], [0.1, 0.9]]
    f = np.array([2, 3, 0, 0, 1, 2], "<u2")
    return struct.pack("<I", 4) + v.tobytes() + struct.pack("<I", len(f)) + f.tobytes()


def eg0(values) -> bytes:
    """Exp-Golomb (order 0) tokens, MSB first, padded with zero bits."""
    bits = []
    for v in values:
        x = v + 1
        n = x.bit_length() - 1
        bits += [0] * n + [int(b) for b in bin(x)[2:]]
    bits += [0] * (-len(bits) % 8)
    return np.packbits(np.array(bits, np.uint8)).tobytes()


def forest_wtr(blocks: np.ndarray, blobs: dict, tile_blocks: int) -> bytes:
    """A one-level forest_map.wtr (codec 0): blocks 0 none, 1 partly (its blob from `blobs`), 2 full."""
    rows, cols = blocks.shape
    g = tile_blocks
    out = struct.pack("<HHHBB", cols // g, rows // g, int(400 * g / 10), 0x29, 0)
    for r in range(rows // g):
        for c in range(cols // g):
            sub = blocks[r * g:(r + 1) * g, c * g:(c + 1) * g]
            if not sub.any():
                out += b"\0"
                continue
            data = [blobs.get((r * g + i // g, c * g + i % g), b"") if sub.ravel()[i] == 1 else b"" for i in range(g * g)]
            sizes = np.array([len(d) for d in data], np.int64)
            offs = np.r_[0, np.cumsum(sizes)[:-1]]
            empty = (sub.ravel() == 0).astype(np.uint8)
            out += b"\1" + offs.astype("<u4").tobytes() + sizes.astype("<u2").tobytes() + empty.tobytes() + b"".join(data)
    return out


def test_wds_reader():
    layout = np.array([[1, 0, 1], [0, 1, 1]], np.uint8)
    a = trees([(0.1, 0.2, 0.5, 1.2, 0), (0.9, 0.8, 1.0, 1.0, 1)])
    b = trees([(0.5, 0.5, 0.0, 1.5, 0)])
    w = fo.read_wds(wds(layout, [("A1", ["oak1.trk", "elm2.trk"], a), ("charred", ["c.trk"], b)]))
    assert w.layout.tolist() == layout.tolist()
    assert [s.name for s in w.sets] == ["A1", "charred"]
    assert [m[0] for m in w.sets[0].models] == ["oak1.trk", "elm2.trk"] and w.sets[0].models[0][1:3] == (10.0, 15.0)
    assert w.sets[0].bark == "trees_setA.tg" and w.sets[0].foliage == "foliage.DDS"
    assert w.sets[0].trees["u"].tolist() == pytest.approx([0.1, 0.9]) and w.sets[1].trees["scale"][0] == 1.5
    # tiles past the layout wrap round; a set number past the sets wraps too
    assert w.set_at(np.array([0, 2, 1]), np.array([0, 3, 0])).tolist() == [1, 1, 0]
    with pytest.raises(fo.WdsError):
        fo.read_wds(wds(layout, [("A1", ["oak1.trk"], a)])[:-3])


def test_tree_model_and_its_three_shapes():
    m = fo.read_tree(trk(10.0), trf(8.0))
    assert len(m.faces) == 2 and len(m.card_faces) == 2 and m.height == pytest.approx(10.0)
    lv0 = fo.tree_parts(m, (100.0, 0.0, 50.0), 0.0, 2.0, 0)
    assert [p[0] for p in lv0] == ["bark", "leaf", "leaf"]  # trunk, then the card crossed twice
    bark = lv0[0][1]
    assert bark[:, 1].max() == pytest.approx(20.0) and bark[:, 0].min() == pytest.approx(99.0)
    lv1 = fo.tree_parts(m, (0.0, 0.0, 0.0), np.pi / 2, 1.0, 1)
    assert [p[0] for p in lv1] == ["leaf", "leaf"]
    # turned a quarter: the card first in the x-y plane now stands in the z-y plane
    assert np.ptp(lv1[0][1][:, 0]) == pytest.approx(0.0, abs=1e-9) and np.ptp(lv1[0][1][:, 2]) == pytest.approx(4.0)
    lv2 = fo.tree_parts(m, (0.0, 0.0, 0.0), 0.0, 1.0, 2)
    assert len(lv2) == 1 and len(lv2[0][2]) == 4 and lv2[0][1][:, 1].max() == pytest.approx(10.0)
    assert lv2[0][3].min(0).tolist() == pytest.approx([0.1, 0.6]) and lv2[0][3].max(0).tolist() == pytest.approx([0.4, 0.9])


def test_partly_forest_blocks_count_their_forest_samples():
    full = eg0([0] * 1024)
    empty = eg0([30] * 100)
    top = eg0([0] * 32 + [30] * 98)  # the first raster row forest, the rest not
    z, cells = fo.block_rasters([full, empty, top])
    assert z.tolist() == [1024, 0, 32]
    assert cells[0].tolist() == [16] * 64 and cells[1].sum() == 0
    assert cells[2][:8].tolist() == [4] * 8 and cells[2][8:].sum() == 0  # all in the northern row of cells
    # several chunks give the same as one
    z2, c2 = fo.block_rasters([full, empty, top] * 3, chunk=2)
    assert z2.tolist() == [1024, 0, 32] * 3 and (c2[6] == cells[0]).all()


def test_cells_follow_the_share_and_the_budget():
    zeros = np.array([1024, 512, 0, 64])
    cells = np.zeros((4, 64), np.int32)
    cells[0] = 16
    cells[1, :32] = 16  # the northern half
    cells[3, 63] = 16
    ch = fo.choose_cells(zeros, cells, np.arange(4), 8)
    assert ch.sum(1).tolist() == [64, 32, 0, 4]
    assert ch[1, :32].all() and not ch[1, 32:].any()
    assert ch[3, 63]
    ch4 = fo.choose_cells(zeros, cells, np.arange(4), 4)
    assert ch4.sum(1).tolist() == [16, 8, 0, 1]
    full = np.zeros((2, 2), np.int64)
    per, chosen, keep = fo.plan(full, np.arange(4), zeros, cells, budget=0)
    assert per == 8 and keep == 1.0 and chosen.sum() == 100
    # a tile whose cells are all chosen is one instance: block 0 four, block 1 two, block 3 four single cells
    assert fo.whole_tiles(ch, 8).tolist() == [[True] * 4, [True, True, False, False], [False] * 4, [False] * 4]
    assert fo.instances(ch, 8) == 4 + 2 + 4 and fo.instances(ch4, 4) == 4 + 2 + 1
    per, chosen, keep = fo.plan(full, np.arange(4), zeros, cells, budget=8 + 10)
    assert per == 8 and keep == 1.0 and chosen.sum() == 100  # merged, 50 m cells fit
    per, chosen, keep = fo.plan(full, np.arange(4), zeros, cells, budget=8 + 9)
    assert per == 4 and keep == 1.0 and chosen.sum() == 25  # 100 m cells fit where 50 m ones do not
    per, chosen, keep = fo.plan(full, np.arange(4), zeros, cells, budget=8 + 5)
    # whole tiles (block 3's 6 % is no tile) are still six: five of them kept
    assert per == 2 and keep == pytest.approx(5 / 6) and chosen.sum() < 6


def _forest_source(tmp_path, blocks, blobs):
    raw = _terrain()
    files = {"/graphics/landscape_x/height.dat": synth.height_dat(raw, 32)}
    corners = {"MapNW": (50.031, 30.0), "MapNE": (50.031, 30.0625), "MapSE": (50.0, 30.0625), "MapSW": (50.0, 30.0)}
    hini = synth.hini(r"graphics\LANDSCAPE_X\height.dat", None, corners, 1.0, 36.0).decode("cp1251")
    hini += '\r\n forest_map="graphics\\LANDSCAPE_X\\forest_map.wtr"'
    files["/graphics/landscape_x/height.hini"] = hini.encode("cp1251")
    files["/graphics/landscape_x/forest_map.wtr"] = forest_wtr(blocks, blobs, 2)
    a = trees([(0.125, 0.125, 0.0, 1.0, 0), (0.625, 0.125, 0.0, 2.0, 0), (0.875, 0.875, 1.0, 1.0, 0)])
    files["/graphics/landscape_x/trees/woods.wds"] = wds(np.zeros((40, 40), np.uint8), [("A1", ["oak1.trk"], a)])
    files["/graphics/landscape_x/trees/oak1.trk"] = trk(10.0)
    files["/graphics/landscape_x/trees/oak1.trf"] = trf(8.0)
    p = tmp_path / "Maps.gtp"
    p.write_bytes(synth.gtp(files))
    e = {x.name: x for x in read_table(p)}
    src = MapSource("landscape_x", parse_hini(e["/graphics/landscape_x/height.hini"].read()),
                    e["/graphics/landscape_x/height.dat"], None, "Great Battles")
    src.files, src.forest = e, e["/graphics/landscape_x/forest_map.wtr"]
    return src, raw


def test_trees_in_the_level(tmp_path):
    # 90 x 70 samples at 50 m: 8 x 10 blocks of 400 m; one full block, one block with its northern half forest
    blocks = np.zeros((10, 12), np.uint8)
    blocks[2, 3] = 2
    blocks[4, 6] = 1
    blocks[6, 2] = 1
    src, raw = _forest_source(tmp_path, blocks, {(4, 6): eg0([0] * 512 + [30] * 50), (6, 2): eg0([0] * 384 + [30] * 62)})
    rec = build(src, tmp_path / "out", max_grid=0, frame="game", water=False, towns=False, textures=False,
                log=lambda s: None)
    f = rec["parts"]["forest"]
    # the full block: four tiles of three trees; the half block: its 32 northern cells of 50 m = its two northern
    # tiles, drawn as two tile instances; the 3/8 block: its 24 northern cells, in which two trees of each tile stand
    assert f["fullBlocks"] == 1 and f["partlyForestBlocks"] == 2 and f["cellMetres"] == 50.0
    assert f["gameTrees"] == 1000 + 500 + 375 and f["kept"] == 1.0
    assert f["trees"] == 6 * 3 + 2 * 2 and f["instances"] == 6 + 2 * 2
    doc, binary = _glb(tmp_path / "out" / "landscape_x.glb")
    nodes = [n for n in doc["nodes"] if n["name"].startswith("plants:il2/landscape_x/")]
    names = sorted(n["name"].rsplit("/", 1)[1] for n in nodes)
    assert names == ["A1-0", "A1-2", "A1-tile"]
    tile = next(n for n in nodes if n["name"].endswith("A1-tile"))
    ex = tile["extras"]
    assert ex["family"] == "trees" and ex["levels"] == ["model", "cards", "standin"] and ex["count"] == 6
    assert ex["lodDistances"] == fo.LOD_DISTANCES and len(ex["lods"]) == 2 and "drawAs" not in ex
    att = tile["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]
    assert set(att) == {"TRANSLATION", "_ROW0", "_ROW1", "_ROW2"}
    t = _floats(doc, binary, att["TRANSLATION"])
    rows = [_floats(doc, binary, att[f"_ROW{k}"]) for k in range(3)]
    assert (rows[0][:, 3] == t[:, 0]).all() and (rows[1][:, 3] == t[:, 1]).all() and (rows[2][:, 3] == t[:, 2]).all()
    assert (rows[1][:, 1] == 1).all() and (rows[0][:, :3] == [1, 0, 0]).all()
    # block (2, 3): its north-west tile's centre 900 m from the north edge, 1300 m east: game x = 3450 - 900
    i = int(np.argmin(np.hypot(t[:, 0] - 2550, t[:, 2] - 1300)))
    assert t[i, [0, 2]].tolist() == pytest.approx([2550.0, 1300.0])
    assert t[i, 1] == pytest.approx(raw[18, 26] / 256, abs=1e-3)  # on the ground's own sample
    # the half block's north-west tile, merged: 1700 m from the north edge, 2500 m east
    assert np.hypot(t[:, 0] - 1750, t[:, 2] - 2500).min() == pytest.approx(0, abs=1e-3)
    # shapes: model 2 + 2 leaf cards x 2 crossed = 6 triangles a tree, cards 4, the stand-in 4
    assert ex["triangles"] == [3 * 6, 3 * 4, 3 * 4]
    # no picture: the trees keep the plain bark and leaf colours
    prim = doc["meshes"][tile["mesh"]]["primitives"]
    assert len(prim) == 2 and all("TEXCOORD_0" not in p["attributes"] for p in prim)


def test_no_forest_and_budget(tmp_path):
    blocks = np.zeros((10, 12), np.uint8)
    blocks[2, 3] = 2
    src, _raw = _forest_source(tmp_path, blocks, {})
    rec = build(src, tmp_path / "a", max_grid=0, frame="game", water=False, towns=False, textures=False, forest=False,
                log=lambda s: None)
    assert "forest" not in rec["parts"]
    doc, _b = _glb(tmp_path / "a" / "landscape_x.glb")
    assert not any(n["name"].startswith("plants:") for n in doc["nodes"])
