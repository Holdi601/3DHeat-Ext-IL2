"""
The ground's colour of a Great Battles map, as one image laid over its heightmap.

Worked out from the map files themselves; no game code was read or disassembled.

A map's `textures.tini` names:

- `texture_map` (`texturemap.bmp`): one pixel per ground tile (800 m: 16 heightmap samples at 50 m), row 0 north,
  column 0 west, spanning the heightmap exactly. Its colour is a key into the `[textures_color]` block:
  `Color="R G B","<tile>.dds"`, the tile's 512-pixel colour texture (fields, meadows, battlefield craters).
- `orientation_map` (`oreintationmap.bmp`, same grid) with `[oreintations]` `Orient=<degrees>,<value>`: the turn of a
  tile, by its red value.
- `far_forest_color` (`forest_color.dds`): the colour of forest seen from afar. Where the forest is comes from
  `forest_map` in `height.hini` (`forest_map.wtr`): per 400 m block none, part or full (`wtr.py`).

`ground_image` puts the tiles together (each shrunk to a few pixels), lays the forest's colour over the blocks the
forest covers (a full block wholly, a part-covered one by `PARTIAL_FOREST`, softened across block edges), and returns
one RGB image of at most `MAX_SIDE` pixels a side. The tiles are stored at about half the brightness the game shows
its ground in (a summer tile averages near 57, 57, 28 of 255; the game's ground shader brightens them with its detail
texture): the image is brightened by `BRIGHTEN` so its colours read as the game's do, less on a snow map whose
tiles are already bright (its brightest 1 % stay at or below 250, so the snow is not drawn plain white).
"""

from __future__ import annotations

import io
import re

import numpy as np

from .textures import decode_dds

MAX_SIDE = 4096
#: Pixels a tile is drawn with, at most (a small map's tiles are not blown up past this).
MAX_TILE_PX = 64
BRIGHTEN = 2.0
#: A winter map is brightened less: its brightest 1 % of pixels stay at or below 250 (snow keeps its shading).
BRIGHT_SHARE = 1.0
BRIGHT_TOP = 250.0
#: How much of a 400 m block forest_map.wtr marks as partly forest is drawn in the forest's colour.
PARTIAL_FOREST = 0.25
#: `Color="R G B","<tile>.dds"`; some maps write the key as nine digits with no spaces (`Color="001000150",...`).
_COLOR = re.compile(r'^\s*Color\s*=\s*"\s*(?:(\d{1,3})\s+(\d{1,3})\s+(\d{1,3})|(\d{3})(\d{3})(\d{3}))\s*"\s*,\s*"([^"]+)"',
                    re.I | re.M)
_ORIENT = re.compile(r"^\s*Orient\s*=\s*(-?\d+)\s*,\s*(\d+)", re.I | re.M)


def _value(text: str, key: str) -> str | None:
    m = re.search(rf'^\s*{key}\s*=\s*"([^"]*)"', text, re.I | re.M)
    return m.group(1).replace("\\", "/").lower().strip("/") if m else None


def _path(p: str) -> str:
    return "/" + p.replace("\\", "/").lower().strip("/")


def _bmp(data: bytes) -> np.ndarray:
    from PIL import Image

    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"), np.uint8)


def _shrink(rgba: np.ndarray, k: int) -> np.ndarray:
    from PIL import Image

    return np.asarray(Image.fromarray(np.ascontiguousarray(rgba[..., :3])).resize((k, k), Image.BOX), np.uint8)


def parse(text: str) -> dict:
    """The parts of a `textures.tini` the ground colour is made from."""
    return {
        "texture_map": _value(text, "texture_map"),
        "orientation_map": _value(text, "orientation_map"),
        "forest_color": _value(text, "far_forest_color"),
        "colors": {tuple(int(v) for v in (m[:3] if m[0] else m[3:6])): _path(m[6]) for m in _COLOR.findall(text)},
        "orient": {int(v): int(d) for d, v in _ORIENT.findall(text)},
    }


def ground_image(tini_text: str, files: dict, forest: bytes | None = None, max_side: int = MAX_SIDE, log=None):
    """The map's ground colour: (RGB uint8 image, info) or None when its files do not give one. `files`: archive path
    ('/graphics/...', lower case) -> Entry; `forest`: the map's `forest_map.wtr`."""
    spec = parse(tini_text)
    tm = files.get(_path(spec["texture_map"])) if spec["texture_map"] else None
    if tm is None or not spec["colors"]:
        return None
    keys = _bmp(tm.read())
    th, tw = keys.shape[:2]
    k = int(max(4, min(MAX_TILE_PX, max_side // max(tw, th))))
    # every tile the map uses, shrunk to k x k; a key without a tile (or one that does not read) is the tiles' average
    code = (keys[..., 0].astype(np.int64) << 16) | (keys[..., 1].astype(np.int64) << 8) | keys[..., 2]
    uniq, inv = np.unique(code, return_inverse=True)
    tiles = np.zeros((len(uniq), k, k, 3), np.uint8)
    ok = np.zeros(len(uniq), bool)
    read: dict = {}
    want = 1 << int(np.ceil(np.log2(max(k, 4))))
    for i, c in enumerate(uniq):
        path = spec["colors"].get((int(c >> 16), int((c >> 8) & 255), int(c & 255)))
        e = files.get(path) if path else None
        if e is None:
            continue
        if path not in read:
            try:
                read[path] = _shrink(decode_dds(e.read(), want), k)
            except Exception as err:  # noqa: BLE001 - one bad tile leaves its cells in the average colour
                read[path] = None
                if log:
                    log(f"  {path}: {err}")
        if read[path] is not None:
            tiles[i] = read[path]
            ok[i] = True
    if not ok.any():
        return None
    tiles[~ok] = tiles[ok].reshape(-1, 3).mean(0).astype(np.uint8)
    idx = inv.reshape(th, tw)
    turn = np.zeros((th, tw), np.int64)
    om = files.get(_path(spec["orientation_map"])) if spec["orientation_map"] else None
    if om is not None and spec["orient"]:
        red = _bmp(om.read())[..., 0]
        if red.shape == (th, tw):
            for val, deg in spec["orient"].items():
                turn[red == val] = (deg // 90) % 4
    stack = np.stack([np.rot90(tiles, q, axes=(1, 2)) for q in range(4)], 1)  # (tiles, 4, k, k, 3)
    img = stack[idx, turn]  # (th, tw, k, k, 3)
    img = img.transpose(0, 2, 1, 3, 4).reshape(th * k, tw * k, 3)
    info = {"tiles": [tw, th], "tilePixels": k, "tileTextures": int(ok.sum()), "missingTiles": int((~ok).sum()),
            "image": [tw * k, th * k]}
    if forest is not None:
        fc = files.get(_path(spec["forest_color"])) if spec["forest_color"] else None
        try:
            img, cover = _forest(img, forest, fc)
            info["forest"] = cover
        except Exception as err:  # noqa: BLE001 - the forest's colour is a bonus over the ground's
            info["forest"] = f"not read ({type(err).__name__}: {err})"
    gain = brighten_gain(img)
    img = (img.astype(np.float32) * gain).clip(0, 255).astype(np.uint8)
    info["brightened"] = gain
    return img, info


def brighten_gain(img: np.ndarray) -> float:
    """`BRIGHTEN`, lowered where it would turn the map white: a snow map's tiles are already bright, so its
    brightest `BRIGHT_SHARE` keep below `BRIGHT_TOP`."""
    top = float(np.percentile(img[::4, ::4].max(-1), 100 - BRIGHT_SHARE)) if img.size else 0.0
    return round(min(BRIGHTEN, BRIGHT_TOP / top), 3) if top > 0 else BRIGHTEN


def _forest(img: np.ndarray, forest: bytes, colour_entry) -> tuple[np.ndarray, dict]:
    """The forest's colour laid over the ground where forest_map.wtr has forest (a full block wholly, a part-covered
    one by `PARTIAL_FOREST`), its block edges softened."""
    from PIL import Image

    from .wtr import FULL, PARTIAL, read_wtr

    grid, info = read_wtr(forest, cell=None)
    cover = np.where(grid == FULL, 1.0, np.where(grid == PARTIAL, PARTIAL_FOREST, 0.0)).astype(np.float32)
    h, w = img.shape[:2]
    a = np.asarray(Image.fromarray(cover).resize((w, h), Image.BILINEAR), np.float32)[..., None]
    if colour_entry is not None:
        col = decode_dds(colour_entry.read(), 64)[..., :3].reshape(-1, 3).mean(0)
    else:
        col = np.array([52.0, 66.0, 38.0])
    out = img.astype(np.float32) * (1 - a) + col[None, None, :] * a
    return out.clip(0, 255).astype(np.uint8), {"blocks": info["counts"], "blockMetres": info["block_m"],
                                               "colour": [int(x) for x in col]}
