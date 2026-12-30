"""
An IL-2 map into the 3DHeat level contract: `ground:<map>` and `water:<map>`
in one `.glb`, with a `.json` beside it that ties the map to the earth.

**Where things are.** A map's `height.hini` gives the latitude and longitude of
its four corners (`MapNW`, `MapNE`, `MapSE`, `MapSW`). Each heightmap sample is
placed by bilinear interpolation between them (row 0 is the north edge, column
0 the west edge; checked on one map against eight known towns, coasts and seas).
Two frames:

- `enu` (default): metres east, altitude, north of an origin, the flat map the
  3DHeat Watcher puts an IL-2 Tacview recording in (`TANGENT_AXES`: x east,
  y altitude, z north, drawn with z mirrored). The glb stores (east, altitude,
  -north), so a recording converted with the same origin (its session's `geo`,
  `--origin <lat> <lon>`) lands on the level. Without `--origin`, the map's
  centre is the origin, and the JSON says so.
- `game`: the game's own metres, as mission files have them: x north from the
  south edge, y the game's height, z east from the west edge. Right-handed as it
  is, so the glb stores (x, y, z).

**Heights.** raw * heightMul / 256 is the game's internal height; the altitude
above sea level subtracts SeaLevel * heightMul (both from height.hini; one
map's file comments its SeaLevel as "-50m", and with it the map's heights come
out at the real range of the region).

**Water.** The map's water map (`height_w.dat`, same codec) holds a water
surface; where it is above the ground there is water: rivers, lakes, the sea.
Each cell of the output grid with water in it becomes a flat quad at the water's
height. Maps without a water map get the sea, at sea level, where the ground is
below it.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import __version__
from .glb import Part, write_glb
from .gtp import Entry
from .heightdat import iter_bands, parse_header, read_sampled
from .hini import Hini, parse_hini

#: Heightmap samples a side at most by default: the large maps (7,000-9,000 samples of 50 m) every 2nd or 3rd
#: sample, 100-150 m. 0 takes every sample, the game's own grid; 1024 is the lighter level of 0.10.
DEFAULT_MAX_GRID = 4096
WGS84_A = 6378137.0
WGS84_E2 = 6.69437999014e-3


@dataclass
class MapSource:
    name: str  # the landscape folder's name
    hini: Hini | None
    height: Entry
    water: Entry | None
    game: str  # "Great Battles" or "Korea"
    #: Game metres (x north, z east) to east/north metres about `origin`, as a 3x2 matrix
    #: applied to (x, z, 1): for a map whose height.hini cannot be read (Korea).
    affine: dict | None = None
    #: Height settings where there is no height.hini to give them: heightMul, SeaLevel.
    heights: dict | None = None
    notes: list[str] = field(default_factory=list)
    wtr: Entry | None = None  # the exact water mask (water.wtr)
    towns: list = field(default_factory=list)  # town ground-decal meshes (towns.mesh, cities.mesh, ...)
    #: The ground's colour (`groundtex.py`): the map's textures.tini, the archive files by path, its forest_map.wtr.
    tini: Entry | None = None
    files: dict | None = None
    forest: Entry | None = None
    #: The buildings, bridges and airfield buildings (`levelobjects.py`): the install's folder (its object models)
    #: and the editor templates that may hold this map's objects (`templates.assign`).
    root: Path | None = None
    templates: list = field(default_factory=list)

    def corners(self) -> dict[str, tuple[float, float]] | None:
        """The four corners' (lat, lon), if the map's height.hini gives them."""
        return self.hini.corners() if self.hini else None


def bilinear_latlon(corners: dict[str, tuple[float, float]], u: np.ndarray, v: np.ndarray):
    """(lat, lon) at fractions u (west to east) and v (north to south) of the map."""
    nw, ne, se, sw = (np.array(corners[k], np.float64) for k in ("MapNW", "MapNE", "MapSE", "MapSW"))
    u, v = u[..., None], v[..., None]
    top = nw + (ne - nw) * u
    bottom = sw + (se - sw) * u
    ll = top + (bottom - top) * v
    return ll[..., 0], ll[..., 1]


def _ecef(lat, lon):
    p, l = np.radians(lat), np.radians(lon)
    n = WGS84_A / np.sqrt(1 - WGS84_E2 * np.sin(p) ** 2)
    return n * np.cos(p) * np.cos(l), n * np.cos(p) * np.sin(l), n * (1 - WGS84_E2) * np.sin(p)


def tangent(lat, lon, lat0: float, lon0: float):
    """East and north metres of (lat, lon) from (lat0, lon0) on the WGS-84 tangent plane - the watcher's `Tangent`."""
    x, y, z = _ecef(lat, lon)
    x0, y0, z0 = _ecef(np.float64(lat0), np.float64(lon0))
    dx, dy, dz = x - x0, y - y0, z - z0
    p, l = math.radians(lat0), math.radians(lon0)
    east = -math.sin(l) * dx + math.cos(l) * dy
    north = -math.sin(p) * math.cos(l) * dx - math.sin(p) * math.sin(l) * dy + math.cos(p) * dz
    return east, north


def inverse_tangent(east, north, lat0: float, lon0: float, iterations: int = 6):
    """(lat, lon) whose `tangent` is (east, north): Newton steps from a spherical first guess."""
    east = np.asarray(east, np.float64)
    north = np.asarray(north, np.float64)
    r = 6371000.0
    lat = lat0 + np.degrees(north / r)
    lon = lon0 + np.degrees(east / (r * np.cos(np.radians(lat))))
    h = 1e-5
    for _ in range(iterations):
        e0, n0 = tangent(lat, lon, lat0, lon0)
        e1, n1 = tangent(lat + h, lon, lat0, lon0)
        e2, n2 = tangent(lat, lon + h, lat0, lon0)
        a, b, c, d = (e1 - e0) / h, (e2 - e0) / h, (n1 - n0) / h, (n2 - n0) / h
        de, dn = east - e0, north - n0
        det = a * d - b * c
        lat = lat + (d * de - b * dn) / det
        lon = lon + (-c * de + a * dn) / det
    return lat, lon


def corners_fit_size(corners: dict[str, tuple[float, float]], width_m: float, height_m: float) -> bool:
    """Whether the corners span about the map's own size (some maps carry another map's corners)."""
    def dist(a, b):
        e, n = tangent(np.array(b[0]), np.array(b[1]), a[0], a[1])
        return float(np.hypot(e, n))
    ew = dist(corners["MapNW"], corners["MapNE"])
    ns = dist(corners["MapNW"], corners["MapSW"])
    return 0.8 < ew / width_m < 1.25 and 0.8 < ns / height_m < 1.25


def _grid_faces(nr: int, nc: int) -> np.ndarray:
    r, c = np.meshgrid(np.arange(nr - 1), np.arange(nc - 1), indexing="ij")
    a = (r * nc + c).ravel()
    b, d, e = a + 1, a + nc, a + nc + 1
    return np.concatenate([np.stack([a, d, b], 1), np.stack([b, d, e], 1)]).astype(np.uint32)


def _water_cells(height: Entry, water: Entry, rows: np.ndarray, cols: np.ndarray, w: int, h: int):
    """Per output cell: how many full-resolution samples have water, and their mean water level (raw)."""
    nr, nc = len(rows) - 1, len(cols) - 1
    count = np.zeros((nr, nc), np.int64)
    total = np.zeros((nr, nc), np.float64)
    # Which output cell each full-resolution row and column falls in.
    col_cell = np.clip(np.searchsorted(cols, np.arange(w), side="right") - 1, 0, nc - 1)
    row_cell = np.clip(np.searchsorted(rows, np.arange(h), side="right") - 1, 0, nr - 1)
    for (r0, g), (_, wt) in zip(iter_bands(height.read()), iter_bands(water.read())):
        wet = wt.astype(np.int32) > g.astype(np.int32)
        if not wet.any():
            continue
        rr, cc = np.nonzero(wet)
        cr, ccell = row_cell[rr + r0], col_cell[cc]
        np.add.at(count, (cr, ccell), 1)
        np.add.at(total, (cr, ccell), wt[rr, cc].astype(np.float64))
    level = np.where(count > 0, total / np.maximum(count, 1), np.nan)
    return count, level


def _water_cells_exact(src: MapSource, rows: np.ndarray, cols: np.ndarray, w: int, h: int, cell: float):
    """As `_water_cells`, from the map's own water mask (water.wtr), narrowed inside its 400 m blocks by the water map."""
    from .heightdat import read_height_dat
    from .wtr import read_wtr, refine

    hraw, _ = read_height_dat(src.height.read(), return_raw=True)
    wraw, _ = read_height_dat(src.water.read(), return_raw=True)
    mask, info = read_wtr(src.wtr.read(), cell=cell)
    spb = int(info.get("samples_per_block", 8))
    mr, mc = min(mask.shape[0], h), min(mask.shape[1], w)
    wet = refine(mask[:mr, :mc], hraw[:mr, :mc], wraw[:mr, :mc], spb=spb).astype(bool)
    nr, nc = len(rows) - 1, len(cols) - 1
    col_cell = np.clip(np.searchsorted(cols, np.arange(mc), side="right") - 1, 0, nc - 1)
    row_cell = np.clip(np.searchsorted(rows, np.arange(mr), side="right") - 1, 0, nr - 1)
    rr, cc = np.nonzero(wet)
    count = np.zeros((nr, nc), np.int64)
    total = np.zeros((nr, nc), np.float64)
    np.add.at(count, (row_cell[rr], col_cell[cc]), 1)
    np.add.at(total, (row_cell[rr], col_cell[cc]), np.maximum(wraw[rr, cc], hraw[rr, cc]).astype(np.float64))
    level = np.where(count > 0, total / np.maximum(count, 1), np.nan)
    return count, level


def _ground_at(heights, rows, cols, h, cell, x, z):
    """The drawn ground's height (bilinear over the output grid) at game positions x (north), z (east)."""
    fr = np.interp(((h - 1) * cell - np.asarray(x, np.float64)) / cell, rows, np.arange(len(rows)))
    fc = np.interp(np.asarray(z, np.float64) / cell, cols, np.arange(len(cols)))
    r0 = np.clip(np.floor(fr).astype(int), 0, len(rows) - 2)
    c0 = np.clip(np.floor(fc).astype(int), 0, len(cols) - 2)
    tr, tc = fr - r0, fc - c0
    return (heights[r0, c0] * (1 - tr) * (1 - tc) + heights[r0 + 1, c0] * tr * (1 - tc)
            + heights[r0, c0 + 1] * (1 - tr) * tc + heights[r0 + 1, c0 + 1] * tr * tc)


def _add_objects(src, kinds_out, record, notes, heights, rows, cols, h, w, cell, latlon, origin, textures, log) -> None:
    """The templates' buildings, bridges and airfield buildings as instanced kinds (`levelobjects.py`)."""
    from . import levelobjects as lo

    hini = src.hini
    lim = [hini.number(k, None) for k in ("limitMinX", "limitMinZ", "limitMaxX", "limitMaxZ")] if hini else []
    if len(lim) != 4 or any(v is None for v in lim) or lim[2] <= lim[0] or lim[3] <= lim[1]:
        lim = [0.0, 0.0, (h - 1) * cell, (w - 1) * cell]
    # never past the heightmap
    lim = (max(lim[0], 0.0), max(lim[1], 0.0), min(lim[2], (h - 1) * cell), min(lim[3], (w - 1) * cell))
    objs, info = lo.load_objects(src.templates, lim, log=log)
    if not len(objs):
        record["parts"]["buildings"] = {"objects": 0, **info}
        return

    if origin is not None:
        def horizontal(x, z):
            lat, lon = latlon(np.asarray(x, np.float64), np.asarray(z, np.float64))
            east, north = tangent(lat, lon, *origin)
            return east, -north
    else:
        def horizontal(x, z):
            return np.asarray(x, np.float64), np.asarray(z, np.float64)

    from .templates import folder_words

    # a winter map draws the plain textures, every other season their summer copies
    models = lo.ObjectModels(src.root, textured=textures, winter=folder_words(src.name)[1] == "wi")
    kinds, images, counts = lo.make_kinds(objs, models, horizontal,
                                          lambda x, z: _ground_at(heights, rows, cols, h, cell, x, z), log=log)
    kinds_out[:] = [kinds, images]
    if models.missing:
        notes.append(f"{len(models.missing)} object models not in the archives (their objects are not drawn)")
    if models.failed:
        notes.append(f"{len(models.failed)} object models not read: " + "; ".join(models.failed[:5]))
    record["parts"]["buildings"] = {
        **counts, **info,
        "what": "buildings, town quarters, bridges and airfield buildings: the objects of the game's editor templates "
                "for this map (data/Template), each model once (props:<model>), every object an instance on the "
                "drawn ground",
    }
    log(f"  buildings: {counts['objects']:,} objects, {counts['kinds']:,} kinds, "
        f"{counts['trianglesFinest']:,} triangles at finest")


def _add_forest(src, kinds_out, record, notes, heights, rows, cols, h, w, cell, latlon, origin, textures, budget,
                log) -> None:
    """The map's forests as instanced trees (`forest.py`): the game's own tree pattern (woods.wds) on its forest map."""
    from . import forest as fo
    from . import textures as tx
    from .glb import Kind, KindPrim
    from .wtr import LAND, FULL, PARTIAL, read_wtr

    files = src.files or {}
    folder = f"/graphics/{src.name}"
    wds = files.get(f"{folder}/trees/woods.wds")
    if wds is None or src.forest is None:
        record["parts"]["forest"] = {"trees": 0, "why": "no woods.wds or forest_map.wtr for this map"}
        return
    woods = fo.read_wds(wds.read())
    grid, info = read_wtr(src.forest.read(), level=0, cell=None, keep_blobs=True)
    cut = None
    cut_e = files.get(src.hini.path("forest_cut") or "") if src.hini else None
    if cut_e is not None:
        try:
            cut, _ = read_wtr(cut_e.read(), level=0, cell=None)
        except Exception as e:  # an unreadable cut map never costs the forest
            notes.append(f"forest_cut.wtr not read ({type(e).__name__}: {e})")
    R = min(grid.shape[0], int(round(h * cell / fo.BLOCK_M)))
    C = min(grid.shape[1], int(round(w * cell / fo.BLOCK_M)))
    allowed = np.ones((R, C), bool)
    if cut is not None and cut.shape[0] >= R and cut.shape[1] >= C:
        allowed = cut[:R, :C] != LAND
    full = np.argwhere((grid[:R, :C] == FULL) & allowed)
    pkeys = [k for k in info["blobs"] if k[0] < R and k[1] < C and allowed[k]]
    log(f"  forest: {len(full):,} full and {len(pkeys):,} partly-forest blocks; reading the partly-forest ones")
    zeros, cellc = fo.block_rasters([info["blobs"][k] for k in pkeys])
    part = np.array(pkeys, np.int64).reshape(-1, 2)
    pk = part[:, 0] * 100003 + part[:, 1] if len(part) else np.zeros(0, np.int64)
    per_side, chosen, keep = fo.plan(full, pk, zeros, cellc, budget)
    per_tile = per_side // 2
    cell_m = fo.BLOCK_M / per_side

    # the trees' models and pictures
    models: dict = {}
    for ts in woods.sets:
        for f, *_ in ts.models:
            if f in models:
                continue
            trk = files.get(f"{folder}/trees/{f.lower()}")
            trf = files.get(f"{folder}/trees/{f.lower().rsplit('.', 1)[0]}.trf")
            if trk is None:
                continue
            try:
                models[f] = fo.read_tree(trk.read(), trf.read() if trf is not None else None)
            except Exception as e:
                notes.append(f"tree model {f} not read ({type(e).__name__}: {e})")
    pixels: dict = {}

    def picture(name, alpha):
        path, e = fo._texture_entry(files, folder, name)
        if e is None or not textures:
            return None
        key = (path, alpha)
        if key not in pixels:
            try:
                img = tx.decode_dds(e.read(), max_side=1024)
            except Exception:
                return None
            if img.shape[2] == 3:
                img = np.concatenate([img, np.full(img.shape[:2] + (1,), 255, np.uint8)], 2)
            pixels[key] = img
        return key

    def prim(key, pos, faces, uv):
        if key[1] is None:  # no picture: the set's plain colour
            col = np.tile(np.array(key[2], np.uint8), (len(pos), 1))
            mat = {"name": f"tree:{key[0]}:colour", "pbrMetallicRoughness": {
                "baseColorFactor": [1.0, 1.0, 1.0, 1.0], "metallicFactor": 0.0, "roughnessFactor": 1.0}}
            return KindPrim(pos, faces, col, mat)
        img = pixels[key]
        rgb = tx.sample_colours(img, uv)
        col = np.c_[np.clip(np.round(rgb * 255), 0, 255), np.full(len(pos), 255)].astype(np.uint8)
        mat = {"name": f"tree:{tx.stem(key[0])}",
               "pbrMetallicRoughness": {"baseColorFactor": [1.0, 1.0, 1.0, 1.0], "metallicFactor": 0.0,
                                        "roughnessFactor": 1.0}}
        if key[1] == "MASK":
            mat.update(alphaMode="MASK", alphaCutoff=0.5, doubleSided=True)
        return KindPrim(pos, faces, col, mat, uv, key)

    # placements: game metres of each instance's centre
    top = (h - 1) * cell
    if origin is not None:
        def horizontal(x, z):
            lat, lon = latlon(np.asarray(x, np.float64), np.asarray(z, np.float64))
            east, north = tangent(lat, lon, *origin)
            return east, -north
    else:
        def horizontal(x, z):
            return np.asarray(x, np.float64), np.asarray(z, np.float64)

    def placements(north_m, east_m, half):
        gx = top - north_m
        gz = east_m
        X, Z = horizontal(gx, gz)
        Y = _ground_at(heights, rows, cols, h, cell, gx, gz)
        Xe, Ze = horizontal(gx, gz + half)
        Ye = _ground_at(heights, rows, cols, h, cell, gx, gz + half)
        Xn, Zn = horizontal(gx + half, gz)
        Yn = _ground_at(heights, rows, cols, h, cell, gx + half, gz)
        a11, a12, a21, a22 = Xe - X, Ze - Z, Xn - X, Zn - Z
        det = a11 * a22 - a12 * a21
        det = np.where(np.abs(det) < 1e-9, 1e-9, det)
        sa = ((Ye - Y) * a22 - a12 * (Yn - Y)) / det
        sb = (a11 * (Yn - Y) - (Ye - Y) * a21) / det
        n = len(X)
        rws = np.zeros((n, 3, 4), np.float32)
        rws[:, 0, 0] = 1
        rws[:, 0, 3] = X
        rws[:, 1, 0] = sa
        rws[:, 1, 1] = 1
        rws[:, 1, 2] = sb
        rws[:, 1, 3] = Y
        rws[:, 2, 2] = 1
        rws[:, 2, 3] = Z
        return np.stack([X, Y, Z], 1).astype(np.float32), rws

    # every instance: (set, piece) -> list of (north, east) centres; piece -1 = a whole tile
    groups: dict = {}
    quad = np.array([[0, 0], [0, 1], [1, 0], [1, 1]])
    ti = np.repeat(full, 4, axis=0) * 2 + np.tile(quad, (len(full), 1)) if len(full) else np.zeros((0, 2), np.int64)
    if len(part):
        # tiles of partly-forest blocks whose cells are all chosen: one tile instance each
        whole = fo.whole_tiles(chosen, per_side)
        wb, wt = np.nonzero(whole)
        if len(wb):
            ti = np.concatenate([ti, part[wb] * 2 + quad[wt]])
            cell_tile = ((np.arange(per_side)[:, None] // per_tile) * 2 + np.arange(per_side)[None, :] // per_tile).ravel()
            chosen = chosen & ~whole[:, cell_tile]
    if len(ti):
        sets = woods.set_at(ti[:, 0], ti[:, 1])
        for s_ in np.unique(sets):
            m = sets == s_
            groups[(int(s_), -1)] = ((ti[m, 0] + 0.5) * fo.TILE_M, (ti[m, 1] + 0.5) * fo.TILE_M)
    if len(part):
        b, k = np.nonzero(chosen)
        ci, cj = k // per_side, k % per_side
        north = part[b, 0] * fo.BLOCK_M + (ci + 0.5) * cell_m
        east = part[b, 1] * fo.BLOCK_M + (cj + 0.5) * cell_m
        tr, tc = part[b, 0] * 2 + ci // per_tile, part[b, 1] * 2 + cj // per_tile
        sets = woods.set_at(tr, tc)
        piece = (ci % per_tile) * per_tile + (cj % per_tile)
        key = sets * 64 + piece
        for kk in np.unique(key):
            m = key == kk
            groups[(int(kk // 64), int(kk % 64))] = (north[m], east[m])

    kinds = []
    drawn = 0
    tris0 = tris_last = 0
    by_piece = {}
    for (si, piece), (nm, em) in sorted(groups.items()):
        ts = woods.sets[si]
        bark = picture(ts.bark, "OPAQUE")
        leaf = picture(ts.foliage, "MASK")
        mats = {"bark": bark if bark is not None else (ts.bark, None, (92, 74, 58, 255)),
                "leaf": leaf if leaf is not None else (ts.foliage, None, (58, 84, 46, 255))}
        if piece < 0:
            idx = np.arange(len(ts.trees))
            centre = (0.5, 0.5)
            half = fo.TILE_M / 2
        else:
            if si not in by_piece:
                by_piece[si] = fo.cell_trees(ts.trees, per_tile)
            idx = by_piece[si][piece]
            pi, pj = piece // per_tile, piece % per_tile
            centre = ((pj + 0.5) / per_tile, (pi + 0.5) / per_tile)
            half = cell_m / 2
        if not len(idx):
            continue
        shapes = fo.shapes_for(ts, models, idx, centre, 0, mats)
        if not shapes[0]:
            continue
        out_shapes = [[prim(*p) for p in shape] for shape in shapes if shape]
        tris = [int(sum(len(p.faces) for p in shape)) for shape in out_shapes]
        pos, rws = placements(np.asarray(nm, np.float64), np.asarray(em, np.float64), half)
        hi = max(float(p.positions[:, 1].max()) for p in out_shapes[0])
        name = f"{ts.name}-{'tile' if piece < 0 else piece}"
        extras = {"kind": f"trees {name}", "family": "trees", "source": "woods.wds",
                  "levels": ["model", "cards", "standin"][:len(out_shapes)], "triangles": tris,
                  "count": int(len(pos)), "trees": int(len(idx)), "height": round(hi, 3),
                  "lodDistances": fo.LOD_DISTANCES[:len(out_shapes) - 1]}
        kinds.append(Kind(f"plants:il2/{src.name}/{name}", out_shapes, pos, None, None, extras, rows=rws))
        drawn += len(pos) * len(idx)
        tris0 += tris[0] * len(pos)
        tris_last += tris[-1] * len(pos)
    from .levelobjects import _fit_images

    images = _fit_images(pixels, 3 << 20) if pixels else {}
    keys = {k: f"{k[0]}|{k[1]}" for k in images}
    for kind in kinds:
        for shape in kind.shapes:
            for p in shape:
                if isinstance(p.image, tuple):
                    p.image = keys.get(p.image)
    if kinds_out:
        kinds_out[0] = list(kinds_out[0]) + kinds
        kinds_out[1] = {**kinds_out[1], **{keys[k]: v for k, v in images.items()}}
    else:
        kinds_out[:] = [kinds, {keys[k]: v for k, v in images.items()}]
    game = int(round(len(full) * 1000 + zeros.astype(np.float64).clip(0, 1024).sum() / 1024 * 1000))
    record["parts"]["forest"] = {
        "trees": int(drawn), "gameTrees": game, "share": round(drawn / max(game, 1), 4),
        "instances": int(sum(len(k.translation) for k in kinds)), "kinds": len(kinds),
        "fullBlocks": int(len(full)), "partlyForestBlocks": int(len(part)), "cellMetres": cell_m,
        "kept": round(keep, 4), "trianglesFinest": int(tris0), "trianglesCoarsest": int(tris_last),
        "sets": [s.name for s in woods.sets], "treeModels": len(models), "images": len(images),
        "lodDistances": fo.LOD_DISTANCES,
        "what": ("the game's trees from woods.wds (its 200 m tiles of 250 trees each, the set of every tile from its "
                 "layout) on forest_map.wtr: full blocks whole, partly-forest blocks with the share of forest their "
                 "stream gives, in cells of " + f"{cell_m:g} m" + " (the shape inside those blocks approximate); "
                 "each tree the game's model (trunk + leaf cards as crossed cards), then cards only, then a stand-in"),
    }
    if keep < 1.0:
        notes.append(f"forest thinned to {keep:.0%} of the partly-forest cells to stay within {budget:,} instances: "
                     f"{drawn:,} of the game's ~{game:,} trees drawn")
    log(f"  forest: {drawn:,} trees ({drawn / max(game, 1):.0%} of ~{game:,}), {record['parts']['forest']['instances']:,}"
        f" instances in {len(kinds)} kinds, cells {cell_m:g} m")


def _add_towns(src, positions, parts, record, notes, heights, rows, cols, h, cell, latlon, origin) -> None:
    """The built-up footprints of towns and villages (the maps' town ground decals), draped 1.5 m over the ground."""
    from .townmesh import read_town_mesh

    vs, fs = [], []
    for entry in src.towns:
        try:
            v, f, _info = read_town_mesh(entry.read(), town_only=True)
        except Exception as e:  # one unreadable decal file costs its towns, not the level
            notes.append(f"{entry.name}: not read ({type(e).__name__}: {e})")
            continue
        if len(f):
            fs.append(np.asarray(f, np.int64) + sum(len(x) for x in vs))
            vs.append(np.asarray(v, np.float64))
    if not vs:
        return
    v = np.concatenate(vs)
    f = np.concatenate(fs)
    x, z = v[:, 0], v[:, 2]
    y = _ground_at(heights, rows, cols, h, cell, x, z) + 1.5
    if origin is not None:
        lat, lon = latlon(x, z)
        east, north = tangent(lat, lon, *origin)
        out = np.stack([east, y, -north], 1)
    else:
        out = np.stack([x, y, z], 1)
    n = np.cross(out[f[:, 1]] - out[f[:, 0]], out[f[:, 2]] - out[f[:, 0]])
    f = np.where((n[:, 1] < 0)[:, None], f[:, [0, 2, 1]], f)  # every footprint faces up
    off = sum(len(p) for p in positions)
    positions.append(out.astype(np.float32))
    parts.append(Part(name=f"ground:{src.name} towns", faces=(f + off).astype(np.uint32), colour=(0.55, 0.36, 0.30)))
    record["parts"]["towns"] = {"triangles": int(len(f)), "files": [e.name for e in src.towns],
                                "what": "built-up footprints (the game's town and village ground decals), flat on the "
                                        "ground; the buildings themselves are not in these files"}


def build(src: MapSource, out_dir: Path, *, max_grid: int = DEFAULT_MAX_GRID, frame: str = "enu",
          origin: tuple[float, float] | None = None, water: bool = True, towns: bool = True, textures: bool = True,
          objects: bool = True, forest: bool = True,
          forest_budget: int | None = None, log=print) -> dict:
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    hini = src.hini
    settings = src.heights or {}
    mul = (hini.number("heightMul", None) if hini else None) or settings.get("heightMul") or 1.0
    sea = hini.number("SeaLevel", None) if hini else None
    if sea is None:
        sea = settings.get("SeaLevel", 0.0)
    payload = src.height.read()
    hd = parse_header(payload)
    w, h, cell = hd["width"], hd["height"], float(hd["cell_size"])
    notes = list(src.notes)
    corners = src.corners()
    if corners and not corners_fit_size(corners, (w - 1) * cell, (h - 1) * cell):
        notes.append("height.hini's corner coordinates do not span this map's size (they look copied from "
                     "another map) and are not used")
        corners = None
    if corners is not None:
        notes = [n for n in notes if not n.startswith("a landmark fit")]  # the map's own corners win
    placed = corners is not None or src.affine is not None
    if frame == "enu" and not placed:
        notes.append("no way to place the map on the earth: written in the game's own metres instead")
        frame = "game"
    step = 1 if max_grid <= 0 else max(1, int(math.ceil(max(w, h) / max_grid)))
    log(f"  {src.name}: {w}x{h} samples at {cell:g} m, every {step}")
    raw, cols, rows, decoded = read_sampled(payload, step)
    del payload
    internal = raw.astype(np.float64) * mul / 256.0
    altitude = internal - sea * mul
    gx = ((h - 1) - rows[:, None]) * cell + 0.0 * cols[None, :]  # game x: north from the south edge
    gz = cols[None, :] * cell + 0.0 * rows[:, None]  # game z: east from the west edge

    def latlon(x, z):
        if corners is not None:
            return bilinear_latlon(corners, z / ((w - 1) * cell), ((h - 1) * cell - x) / ((h - 1) * cell))
        m = np.array(src.affine["matrix"], np.float64)
        e = x * m[0, 0] + z * m[1, 0] + m[2, 0]
        n = x * m[0, 1] + z * m[1, 1] + m[2, 1]
        return inverse_tangent(e, n, *src.affine["origin"])

    record: dict = {
        "format": "heat3d-il2-level",
        "tool": f"heat3d-il2-level {__version__}",
        "game": src.game,
        "map": src.name,
        "files": {"height": src.height.name or f"{src.height.archive.name}@{src.height.offset}",
                  "water": (src.water.name or f"{src.water.archive.name}@{src.water.offset}") if src.water else None},
        "heightmap": {"samples": [w, h], "cell": cell, "step": step, "heightMul": mul, "seaLevel": sea,
                      "metres": "altitude = raw * heightMul / 256 - SeaLevel * heightMul",
                      "settingsFrom": "height.hini" if hini else "estimated (see notes)",
                      "sectors": hd["sectors_x"] * hd["sectors_y"], "badSectors": decoded["bad_sectors"],
                      "suspiciousSectors": decoded["suspicious_sectors"]},
        "notRead": ["buildings no editor template places (a mission may add its own), objects' damaged states (drawn "
                    "intact) and the runways' ground decals",
                    "the exact forest edge inside forest_map.wtr's partly-forest 400 m blocks (their share of forest "
                    "is read, the shape inside is approximate)",
                    "the exact shore inside water.wtr's 400 m blocks (narrowed with the water map instead)",
                    "the ground's fine detail (each 800 m ground tile is drawn a few pixels wide; detail, bump and "
                    "road textures are not drawn)"],
    }
    if hini:
        lim = {k: hini.number(k) for k in ("limitMinX", "limitMinZ", "limitMaxX", "limitMaxZ")}
        record["playArea"] = {"gameMetres": lim, "note": "x north from the south edge, z east from the west edge"}
    if placed:
        xs = np.array([(h - 1) * cell, (h - 1) * cell, 0.0, 0.0])
        zs = np.array([0.0, (w - 1) * cell, (w - 1) * cell, 0.0])
        la, lo = latlon(xs, zs)
        names = ("MapNW", "MapNE", "MapSE", "MapSW")
        record["corners"] = {k: {"lat": round(float(a), 6), "lon": round(float(b), 6)} for k, a, b in zip(names, la, lo)}
        record["extent"] = {"south": round(float(la.min()), 6), "north": round(float(la.max()), 6),
                            "west": round(float(lo.min()), 6), "east": round(float(lo.max()), 6)}
        if corners is not None:
            record["georeference"] = ("height.hini's MapNW/NE/SE/SW: each sample placed by bilinear interpolation "
                                      "of the corners (row 0 north, column 0 west)")
        else:
            record["georeference"] = {"method": "affine fit of the game's metres to real landmarks", **src.affine}
    if notes:
        record["notes"] = notes

    if frame == "enu":
        lat, lon = latlon(gx, gz)
        if origin is None:
            c_lat, c_lon = latlon(np.array((h - 1) * cell / 2), np.array((w - 1) * cell / 2))
            origin = (round(float(c_lat), 6), round(float(c_lon), 6))
        east, north = tangent(lat, lon, *origin)

        def to_xyz(y):
            return np.stack([np.broadcast_to(east, y.shape).ravel(), y.ravel(),
                             -np.broadcast_to(north, y.shape).ravel()], 1)

        heights = altitude
        record["frame"] = {"name": "enu", "origin": {"lat": origin[0], "lon": origin[1]},
                           "axes": "glb (x, y, z) = (east, altitude above sea level, -north) metres from the origin: "
                                   "the 3DHeat Watcher's Tacview flat map with its flipZ; convert a recording with "
                                   "the same origin (its session geo) and it lands on the level"}
        record["geo"] = {"lat0": origin[0], "lon0": origin[1]}
    else:
        def to_xyz(y):
            return np.stack([np.broadcast_to(gx, y.shape).ravel(), y.ravel(),
                             np.broadcast_to(gz, y.shape).ravel()], 1)

        heights = internal
        record["frame"] = {"name": "game",
                           "axes": "glb (x, y, z) = game (x north from the south edge, y the game's height, "
                                   "z east from the west edge) metres; altitude = y - SeaLevel * heightMul"}

    verts = to_xyz(heights).astype(np.float32)
    faces = _grid_faces(len(rows), len(cols))
    # Make the ground face up whatever the frame did to the winding.
    n = np.cross(verts[faces[:10, 1]] - verts[faces[:10, 0]], verts[faces[:10, 2]] - verts[faces[:10, 0]])
    if n[:, 1].sum() < 0:
        faces = faces[:, [0, 2, 1]]
    positions = [verts]
    parts = [Part(name=f"ground:{src.name}", faces=faces, colour=(0.42, 0.40, 0.34))]
    record["parts"] = {"ground": {"triangles": int(len(faces)), "height": [float(heights.min()), float(heights.max())]}}
    ground_uv = None
    if textures and src.tini is not None and src.files is not None:
        try:
            from .groundtex import ground_image

            got = ground_image(src.tini.read().decode("latin1", "replace"), src.files,
                               src.forest.read() if src.forest is not None else None, log=log)
        except Exception as e:  # the ground's colour never costs the level
            got = None
            notes.append(f"the ground's colour not read ({type(e).__name__}: {e})")
        if got is not None:
            image, tex_info = got
            parts[0].texture = image
            # the tile map spans the heightmap: sample (row, column) at (column / width, row / height) of the image
            uu = np.broadcast_to(cols[None, :] / float(w), (len(rows), len(cols)))
            vv = np.broadcast_to(rows[:, None] / float(h), (len(rows), len(cols)))
            ground_uv = np.stack([uu.ravel(), vv.ravel()], 1).astype(np.float32)
            record["parts"]["ground"]["texture"] = {"from": "textures.tini: texturemap.bmp tiles"
                                                    + (" and forest_map.wtr blocks" if "forest" in tex_info else ""),
                                                    **tex_info}
            log(f"  ground colour {tex_info['image'][0]}x{tex_info['image'][1]} from {tex_info['tileTextures']} tiles")

    if water:
        nr, nc = len(rows) - 1, len(cols) - 1
        offset = sea * mul if frame == "enu" else 0.0
        exact = False
        if src.water is not None and src.wtr is not None:
            try:
                count, level_raw = _water_cells_exact(src, rows, cols, w, h, cell)
                exact = True
            except Exception as e:  # an unreadable mask: fall back to the water map alone
                notes.append(f"water.wtr not read ({type(e).__name__}: {e}); water from the water map alone")
        if src.water is not None and not exact:
            count, level_raw = _water_cells(src.height, src.water, rows, cols, w, h)
        if src.water is not None:
            # A cell is water where at least half its samples are: "any" floods every low field that
            # touches a stream once the grid is coarser than the water map.
            # The exact mask has no marsh noise, so a third of a cell is enough there (rivers stay joined).
            cells = np.diff(rows)[:, None] * np.diff(cols)[None, :]
            wet = count >= (0.3 if exact else 0.5) * np.maximum(cells, 1)
            level = level_raw * mul / 256.0 - offset
        else:
            lowest = np.minimum(np.minimum(heights[:-1, :-1], heights[1:, :-1]),
                                np.minimum(heights[:-1, 1:], heights[1:, 1:]))
            wet = lowest < sea * mul - offset
            level = np.full((nr, nc), sea * mul - offset)
        rr, cc = np.nonzero(wet)
        if len(rr):
            corner_r = np.stack([rr, rr, rr + 1, rr + 1], 1).ravel()
            corner_c = np.stack([cc, cc + 1, cc + 1, cc], 1).ravel()
            base = to_xyz(np.zeros_like(heights)).reshape(len(rows), len(cols), 3)
            wv = base[corner_r, corner_c].astype(np.float64)
            wv[:, 1] = np.repeat(level[rr, cc], 4)
            k = np.arange(len(rr), dtype=np.uint32) * 4
            wf = np.concatenate([np.stack([k, k + 3, k + 1], 1), np.stack([k + 1, k + 3, k + 2], 1)])
            nn = np.cross(wv[wf[:1, 1]] - wv[wf[:1, 0]], wv[wf[:1, 2]] - wv[wf[:1, 0]])
            if nn[0, 1] < 0:
                wf = wf[:, [0, 2, 1]]
            off = sum(len(p) for p in positions)
            positions.append(wv.astype(np.float32))
            parts.append(Part(name=f"water:{src.name}", faces=(wf + off).astype(np.uint32), colour=(0.16, 0.30, 0.42)))
            record["parts"]["water"] = {"cells": int(len(rr)), "of": int(nr * nc),
                                        "source": ("water.wtr blocks, narrowed by the water map" if src.water is not None and exact
                                                   else "water map" if src.water is not None else "sea level")}

    if towns and src.towns:
        _add_towns(src, positions, parts, record, notes, heights, rows, cols, h, cell, latlon,
                   origin if frame == "enu" else None)
        if notes:
            record["notes"] = notes

    kinds: list = []
    if objects and src.templates:
        try:
            _add_objects(src, kinds, record, notes, heights, rows, cols, h, w, cell, latlon,
                         origin if frame == "enu" else None, textures, log)
        except Exception as e:  # the buildings never cost the level
            notes.append(f"buildings not read ({type(e).__name__}: {e})")
        if notes:
            record["notes"] = notes

    if forest and src.forest is not None:
        from .forest import DEFAULT_BUDGET

        try:
            _add_forest(src, kinds, record, notes, heights, rows, cols, h, w, cell, latlon,
                        origin if frame == "enu" else None, textures,
                        DEFAULT_BUDGET if forest_budget is None else forest_budget, log)
        except Exception as e:  # the forest never costs the level
            notes.append(f"forest not read ({type(e).__name__}: {e})")
        if notes:
            record["notes"] = notes

    glb_path = out_dir / f"{src.name}.glb"
    tmp = glb_path.with_suffix(".glb.part")
    allpos = np.concatenate(positions)
    uvs = None
    if ground_uv is not None:
        uvs = np.zeros((len(allpos), 2), np.float32)
        uvs[:len(ground_uv)] = ground_uv
    write_glb(tmp, allpos, parts=parts, uvs=uvs, kinds=kinds[0] if kinds else None,
              kind_images=kinds[1] if kinds else None)
    tmp.replace(glb_path)
    record["seconds"] = round(time.time() - t0, 1)
    (out_dir / f"{src.name}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record
