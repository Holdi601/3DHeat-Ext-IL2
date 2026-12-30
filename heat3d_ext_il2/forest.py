"""
IL-2 Sturmovik: Great Battles forests as instanced trees.

Worked out from the map files alone; no game code was read or disassembled.

What the game stores
--------------------
``height.hini`` names ``forest_map.wtr`` (where the forests are, `wtr.py`) and
``forest_cut.wtr``; the map's ``trees`` folder holds ``woods.wds`` and the tree
models (``<name>.trk`` trunk and branches, ``<name>.trf`` leaf cards).

``woods.wds`` (decoded completely, every byte accounted for on all 13 distinct
files of the install)::

    char  source_bitmap[260]        the editor's layout bitmap path (and stack bytes)
    u8    0
    u16   rows                      layout rows (north to south)
    u16   0
    u8    layout[rows * cols]       the tree set of each 200 m tile, row-major
    u32   sets
    sets * 3852-byte set:
        char name[32]; char bark_normals[64], bark[64], normals[64], foliage[64]; u16
        8 * { f32 a, f32 b, u8 flag, char model[35] }      the set's tree models
        u8 models; u8; u16; u16 x, y [250 + spare]          positions in 1/1000 of a tile
        ...; u32 trees; u16
    sets * tree group (the first group's u16 count is the last u16 of the last set):
        [u16 trees] trees * { f32 u, f32 v, f32 turn (radians), f32 scale, u16 model }

``cols`` follows from the file length.  A set is a 200 m tile of 250 trees
(the hini's "TreesBlockSize = 16*50/4 = 200"); the layout picks a set per
tile, so the trees are the game's own pattern, tree by tree.

``.trk``: u32 n, n * {pos[3], wind[4], normal[3], uv[2]} (Y up, metres), u32 k, u16 index[k].
``.trf``: u32 n, n * {corner[3], shade, centre[3], 8 * f32, uv[2]}, u32 k, u16 index[k]: camera-facing leaf cards
(four corners each, the corner an offset in the screen plane); drawn here as two crossed upright cards.

Where the trees stand
---------------------
``forest_map.wtr`` gives each 400 m block as no forest, full forest or partly
forest.  The partly-forest blocks carry an Exp-Golomb coded bit stream whose
syntax is only partly known: a ``0`` token is one forest sample of a 32 x 32
raster (12.5 m; a block with forest all round holds up to ~970 of them, an empty
one none), row-major from the north-west corner.  The other tokens (runs, edges)
are not understood.  So a partly-forest block gets exactly as many trees as its
``0`` tokens say (the share of forest), placed where its ``0`` tokens fall when
the other tokens are given a width growing with their value - the amount per
block is the game's, the shape inside the block approximate.
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

import numpy as np

TILE_M = 200.0
BLOCK_M = 400.0
RASTER = 32  # samples per block side in forest_map.wtr's partly-forest blocks
#: A tile's trees are cut into CELLS x CELLS kinds (a cell is one instance); a full block's tiles are one instance.
SET_STRIDE = 3852
#: Instances (cells and tiles) a level holds at most; past this the cells grow (100 m, then
#: whole 200 m tiles) and only then are thinned evenly, and the record says so.
DEFAULT_BUDGET = 2_500_000
#: The distances (level metres at 1080 px / 60 deg) up to which the model and the cards are drawn; the stand-in after.
LOD_DISTANCES = [350.0, 1600.0]


class WdsError(ValueError):
    pass


@dataclass
class TreeSet:
    name: str
    bark: str
    foliage: str
    models: list  # [(file, a, b, flag)]
    trees: np.ndarray  # structured: u, v, turn, scale, model


@dataclass
class Woods:
    layout: np.ndarray  # (rows, cols) uint8: tile -> set
    sets: list = field(default_factory=list)

    def set_at(self, tile_row: np.ndarray, tile_col: np.ndarray) -> np.ndarray:
        r, c = self.layout.shape
        v = self.layout[np.mod(tile_row, r), np.mod(tile_col, c)].astype(np.int64)
        return np.mod(v, max(1, len(self.sets)))


_TREE = np.dtype([("u", "<f4"), ("v", "<f4"), ("turn", "<f4"), ("scale", "<f4"), ("model", "<u2")])


def _cstr(b: bytes) -> str:
    return b.split(b"\0", 1)[0].decode("latin1", "replace")


def read_wds(data: bytes) -> Woods:
    data = bytes(data)
    if len(data) < 270:
        raise WdsError("too short")
    rows = struct.unpack_from("<H", data, 261)[0]
    if not rows:
        raise WdsError("no layout rows")
    for cols in range(1, (len(data) - 265) // rows + 1):
        p = 265 + rows * cols
        if p + 4 > len(data):
            break
        n = struct.unpack_from("<I", data, p)[0]
        if not 1 <= n <= 64 or p + 4 + n * SET_STRIDE > len(data):
            continue
        q = p + 4 + n * SET_STRIDE
        counts, ok = [], True
        for k in range(n):
            if k:
                if q + 2 > len(data):
                    ok = False
                    break
                c = struct.unpack_from("<H", data, q)[0]
                q += 2
            else:
                c = struct.unpack_from("<H", data, q - 2)[0]
            counts.append(c)
            q += c * _TREE.itemsize
        if ok and q == len(data):
            break
    else:
        raise WdsError("layout size not found")
    layout = np.frombuffer(data, np.uint8, rows * cols, 265).reshape(rows, cols)
    woods = Woods(layout=layout)
    s0 = 265 + rows * cols + 4
    q = s0 + n * SET_STRIDE
    for k in range(n):
        s = s0 + k * SET_STRIDE
        name = _cstr(data[s:s + 32])
        bark = _cstr(data[s + 96:s + 160])
        foliage = _cstr(data[s + 224:s + 288])
        models = []
        for i in range(8):
            e = s + 290 + i * 44
            f = _cstr(data[e + 9:e + 44])
            if f:
                a, b = struct.unpack_from("<ff", data, e)
                models.append((f, float(a), float(b), data[e + 8]))
        if k:
            q += 2
        if q + counts[k] * _TREE.itemsize > len(data):
            raise WdsError("tree group past the end")
        trees = np.frombuffer(data, _TREE, counts[k], q).copy()
        q += counts[k] * _TREE.itemsize
        woods.sets.append(TreeSet(name, bark, foliage, models, trees))
    return woods


@dataclass
class TreeModel:
    """One tree: its trunk mesh and its leaf cards."""

    pos: np.ndarray
    uv: np.ndarray
    faces: np.ndarray
    card_corner: np.ndarray  # (n, 2): offsets in the card's plane (right, up)
    card_centre: np.ndarray  # (n, 3)
    card_uv: np.ndarray
    card_faces: np.ndarray

    @property
    def height(self) -> float:
        tops = [self.pos[:, 1].max()] if len(self.pos) else []
        if len(self.card_centre):
            tops.append(float((self.card_centre[:, 1] + np.abs(self.card_corner[:, 1])).max()))
        return float(max(tops)) if tops else 1.0


def _mesh(data: bytes, stride: int):
    n = struct.unpack_from("<I", data, 0)[0]
    v = np.frombuffer(data, "<f4", n * stride // 4, 4).reshape(n, stride // 4)
    p = 4 + n * stride
    k = struct.unpack_from("<I", data, p)[0]
    f = np.frombuffer(data, "<u2", k, p + 4).astype(np.int64)
    if p + 4 + 2 * k != len(data) or k % 3 or (k and f.max() >= n):
        raise WdsError("mesh size")
    return v, f.reshape(-1, 3)


def read_tree(trk: bytes, trf: bytes | None) -> TreeModel:
    v, f = _mesh(trk, 48)
    if trf:
        c, cf = _mesh(trf, 68)
        corner, centre, cuv = c[:, 0:2], c[:, 4:7], c[:, 15:17]
    else:
        corner, centre, cuv, cf = (np.zeros((0, 2)), np.zeros((0, 3)), np.zeros((0, 2)), np.zeros((0, 3), np.int64))
    return TreeModel(v[:, 0:3].astype(np.float64), v[:, 10:12].astype(np.float64), f,
                     corner.astype(np.float64), centre.astype(np.float64), cuv.astype(np.float64), cf)


def _turn(p: np.ndarray, phi: float) -> np.ndarray:
    c, s = math.cos(phi), math.sin(phi)
    out = p.copy()
    out[:, 0] = c * p[:, 0] + s * p[:, 2]
    out[:, 2] = -s * p[:, 0] + c * p[:, 2]
    return out


def tree_parts(m: TreeModel, at, phi: float, scale: float, level: int):
    """One tree placed at `at` (3,), turned `phi`, scaled: [(kind, positions, faces, uvs)] for level 0 (trunk + crossed
    cards), 1 (crossed cards) or 2 (the stand-in: one crossed pair the tree's size, the first card's picture)."""
    at = np.asarray(at, np.float64)
    out = []
    if level == 0 and len(m.faces):
        out.append(("bark", _turn(m.pos * scale, phi) + at, m.faces, m.uv))
    if level in (0, 1) and len(m.card_faces):
        for axis in ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)):
            ax = np.array(axis)
            p = m.card_centre + m.card_corner[:, 0:1] * ax + m.card_corner[:, 1:2] * np.array([0.0, 1.0, 0.0])
            out.append(("leaf", _turn(p * scale, phi) + at, m.card_faces, m.card_uv))
    if level == 2:
        h = m.height * scale
        w = h * 0.3
        if len(m.card_uv) >= 4:
            u0, v0 = m.card_uv[:4].min(0)
            u1, v1 = m.card_uv[:4].max(0)
        else:
            u0, v0, u1, v1 = 0.0, 0.0, 1.0, 1.0
        quads = []
        for ax in ((1.0, 0.0), (0.0, 1.0)):
            e = np.array([ax[0], 0.0, ax[1]]) * w
            up = np.array([0.0, h, 0.0])
            base = np.array([0.0, h * 0.25, 0.0])
            quads.append(np.array([base - e, base + e, base + e + up * 0.75, base - e + up * 0.75]))
        p = np.concatenate(quads) + at
        f = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], np.int64)
        uv = np.tile(np.array([[u0, v1], [u1, v1], [u1, v0], [u0, v0]]), (2, 1))
        out.append(("leaf", p, f, uv))
    return out


# ---------------------------------------------------------------- forest_map.wtr's partly-forest blocks


def block_rasters(blobs: list[bytes], chunk: int = 40000):
    """For each partly-forest block: (zeros, cells) - the count of its `0` tokens (forest samples of 1024) and an
    8 x 8 count of where they fall (50 m cells, row 0 north), by the width rule in the module notes."""
    nb = len(blobs)
    zeros = np.zeros(nb, np.int64)
    cells = np.zeros((nb, 64), np.int32)
    for c0 in range(0, nb, chunk):
        part = blobs[c0:c0 + chunk]
        lens = np.array([len(b) * 8 for b in part], np.int64)
        ends = np.cumsum(lens)
        starts = ends - lens
        bits = np.unpackbits(np.frombuffer(b"".join(part), np.uint8))
        ones = np.flatnonzero(bits)
        nxt = np.searchsorted(ones, np.arange(len(bits)))
        nxt_pos = np.where(nxt < len(ones), ones[np.minimum(nxt, len(ones) - 1)], len(bits) + 64)
        z = np.minimum(nxt_pos - np.arange(len(bits)), 60).astype(np.int64)
        del nxt, nxt_pos, ones
        pos = starts.copy()
        idx = np.arange(len(part))
        rec_b, rec_p = [], []
        while len(idx):
            p = pos[idx]
            zp = z[np.minimum(p, len(z) - 1)]
            ln = 2 * zp + 1
            ok = (p < ends[idx]) & (p + ln <= ends[idx])
            idx, p, ln = idx[ok], p[ok], ln[ok]
            rec_b.append(idx)
            rec_p.append(p)
            pos[idx] = p + ln
        b = np.concatenate(rec_b) if rec_b else np.zeros(0, np.int64)
        p = np.concatenate(rec_p) if rec_p else np.zeros(0, np.int64)
        order = np.lexsort((p, b))
        b, p = b[order], p[order]
        zp = z[p]
        val = np.zeros(len(p), np.float64)
        big = zp > 0
        if big.any():
            pb, zb = p[big], zp[big]
            acc = np.zeros(len(pb), np.float64)
            for k in range(int(zb.max())):
                take = k < zb
                bit = bits[np.minimum(pb + zb + 1 + k, len(bits) - 1)]
                acc = np.where(take, acc * 2 + bit, acc)
            val[big] = (2.0 ** zb) - 1 + acc
        isz = zp == 0
        nz = np.bincount(b, weights=isz, minlength=len(part)).astype(np.int64)
        w = np.where(isz, 0.0, (val + 1.0) / 3.0)
        wsum = np.bincount(b, weights=w, minlength=len(part))
        scale = np.where(wsum > 0, np.maximum(RASTER * RASTER - nz, 0) / np.maximum(wsum, 1e-9), 0.0)
        span = np.where(isz, 1.0, w * scale[b])
        cs = np.cumsum(span)
        first = np.searchsorted(b, np.arange(len(part)))
        base = np.where(first > 0, cs[np.maximum(first - 1, 0)], 0.0)
        start = cs - span - base[b]
        px = np.floor(start[isz]).astype(np.int64)
        bz = b[isz]
        keep = px < RASTER * RASTER
        px, bz = px[keep], bz[keep]
        cell = (px // RASTER // 4) * 8 + (px % RASTER) // 4
        cells[c0:c0 + len(part)] = np.bincount(bz * 64 + cell, minlength=len(part) * 64).reshape(len(part), 64)
        zeros[c0:c0 + len(part)] = nz
        del bits, z
    return zeros, cells


def choose_cells(zeros: np.ndarray, cells: np.ndarray, keys: np.ndarray, per_side: int) -> np.ndarray:
    """Which of a partly-forest block's per_side x per_side cells carry trees: as many as its share of forest says
    (rounded), the ones its forest samples fall in most. Returns (blocks, per_side**2) bool."""
    n = per_side * per_side
    f = 8 // per_side
    dens = cells.reshape(-1, per_side, f, per_side, f).sum((2, 4)).reshape(-1, n).astype(np.float64)
    want = np.clip(np.round(np.minimum(zeros, RASTER * RASTER) / (RASTER * RASTER) * n), 0, n).astype(np.int64)
    # ties broken by a fixed hash of the block, so the same map always gives the same cells
    jitter = ((keys[:, None] * 2654435761 + np.arange(n)[None, :] * 40503) % 1000) / 1e6
    order = np.argsort(-(dens + jitter), axis=1, kind="stable")
    rank = np.empty_like(order)
    rank[np.arange(len(order))[:, None], order] = np.arange(n)[None, :]
    return rank < want[:, None]


__all__ = ["BLOCK_M", "DEFAULT_BUDGET", "LOD_DISTANCES", "TILE_M", "TreeModel", "TreeSet", "WdsError", "Woods",
           "block_rasters", "choose_cells", "read_tree", "read_wds", "tree_parts"]


# ---------------------------------------------------------------- kinds


def _texture_entry(files: dict, folder: str, name: str):
    """A set's texture by the name woods.wds gives (often `.tga`): the map's trees folder holds it as `.dds`."""
    stem = name.rsplit(".", 1)[0].lower()
    for cand in (f"{folder}/trees/{stem}.dds", f"{folder}/trees/{name.lower()}"):
        if cand in files:
            return cand, files[cand]
    return None, None


def cell_trees(trees: np.ndarray, per_tile: int):
    """The set's trees by cell of a tile cut per_tile x per_tile (row 0 north): {cell: indices}."""
    i = np.clip(np.floor(trees["v"].astype(np.float64) * per_tile), 0, per_tile - 1).astype(np.int64)
    j = np.clip(np.floor(trees["u"].astype(np.float64) * per_tile), 0, per_tile - 1).astype(np.int64)
    key = i * per_tile + j
    return {int(k): np.flatnonzero(key == k) for k in range(per_tile * per_tile)}


def shapes_for(tset: TreeSet, models: dict, idx: np.ndarray, centre_uv, size_m: float, mats: dict):
    """The three shapes (model, cards, stand-in) of a group of a set's trees, around (u, v) `centre_uv` of the tile:
    [[(material key, positions, faces, uvs)]] per level, each material's triangles merged."""
    from .glb import compute_normals  # noqa: F401  (normals: the viewer computes them)

    out = []
    for level in range(3):
        acc: dict = {}
        for t in tset.trees[idx]:
            mi = int(t["model"])
            if mi >= len(tset.models):
                continue
            m = models.get(tset.models[mi][0])
            if m is None:
                continue
            at = ((float(t["u"]) - centre_uv[0]) * TILE_M, 0.0, (float(t["v"]) - centre_uv[1]) * TILE_M)
            for what, pos, faces, uv in tree_parts(m, at, float(t["turn"]), float(t["scale"]), level):
                key = mats.get(what)
                if key is None:
                    continue
                a = acc.setdefault(key, [[], [], [], 0])
                a[0].append(pos)
                a[1].append(faces + a[3])
                a[2].append(uv)
                a[3] += len(pos)
        out.append([(k, np.concatenate(a[0]), np.concatenate(a[1]), np.concatenate(a[2])) for k, a in acc.items()])
    return out


def whole_tiles(chosen: np.ndarray, per_side: int) -> np.ndarray:
    """Which of a block's four 200 m tiles have every one of their cells chosen: (blocks, 4) bool, row-major.
    Such a tile is drawn as one tile instance: the same trees, one instance instead of (per_side / 2)^2."""
    t = per_side // 2
    return chosen.reshape(-1, 2, t, 2, t).all(axis=(2, 4)).reshape(-1, 4)


def instances(chosen: np.ndarray, per_side: int) -> int:
    """Instances the chosen cells take, whole tiles merged."""
    if not len(chosen):
        return 0
    whole = int(whole_tiles(chosen, per_side).sum())
    return int(chosen.sum()) - whole * (per_side // 2) ** 2 + whole


def plan(full_blocks: np.ndarray, part_keys: np.ndarray, zeros: np.ndarray, cells: np.ndarray,
         budget: int = DEFAULT_BUDGET):
    """Which cell size the partly-forest blocks are cut in (8: 50 m, 4: 100 m, 2: 200 m per block side), the chosen
    cells, and the share of them kept within `budget` instances (full blocks are four tile instances each, and so is
    every tile of a partly-forest block whose cells are all chosen). The finest cells that fit are used; only when
    even whole tiles do not fit are cells left out, evenly."""
    tiles = 4 * int(len(full_blocks))
    for per_side in (8, 4, 2):
        chosen = choose_cells(zeros, cells, part_keys, per_side) if len(zeros) else np.zeros((0, per_side ** 2), bool)
        n = instances(chosen, per_side)
        if budget <= 0 or tiles + n <= budget or per_side == 2:
            break
    keep = 1.0 if budget <= 0 or tiles + n <= budget else max(0.0, (budget - tiles) / max(n, 1))
    if keep < 1.0:
        h = ((part_keys[:, None] * 2246822519 + np.arange(chosen.shape[1])[None, :] * 3266489917) % 1000003) / 1000003.0
        chosen &= h < keep
    return per_side, chosen, keep


__all__ += ["cell_trees", "instances", "plan", "shapes_for", "whole_tiles"]
