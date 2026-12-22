"""
A map's buildings, bridges and airfield buildings in its level: the templates' objects (`templates.py`) drawn with
the game's own models, each model once as an instanced kind, every placement an instance.

**Kinds.** Each model the map's objects use is read once (`.mgm`, `mgm.py`, from the install's `Graphics*.gtp`)
and written as one node `props:<model>` with `EXT_mesh_gpu_instancing` (TRANSLATION, ROTATION, SCALE per
placement) and `extras` kind, family, lods, levels, triangles, count, height, lodDistances and drawAs
"structure": the level contract the other 3DHeat extractors write.

**Levels of detail.** A model's node names start with two digits: the first its level of detail (0 the finest),
the second its state (0 intact, 1 destroyed). The intact nodes of each level make one shape, finest first; nodes
without the digits belong to every shape. A town quarter model (`graphics/blocks`) has one level.

**Placement.** An object's model is turned about the vertical by its YOri (degrees from the game's north towards
its east, the model's front along its x), stands on the level's own ground (the drawn grid's height under its
origin) and is placed in the level's frame by the same conversion as the ground: in the `enu` frame its turn
also takes the local direction of the game's north there.

**Colour.** A material whose base-colour texture the archives hold is drawn with it (at most KIND_IMAGE_SIDE pixels,
all images together within LEVEL_IMAGE_BUDGET bytes); the others with the colour the model gives, grey without.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import mgm
from . import templates as tpl
from .glb import Kind, KindPrim
from .gtp import Entry, read_table

#: Longest side of a kind's image, and the most image bytes a level carries (the largest are halved until it fits).
KIND_IMAGE_SIDE = 512
LEVEL_IMAGE_BUDGET = 64_000_000
#: A template is the map's when at least this share of its objects lies inside the map's play area.
MIN_INSIDE = 0.5
#: Where a kind hands its shape over to the next coarser one: pixels on screen across (each step), seen from
#: LOD_FOCAL_PX (a 1080-pixel-high view at 60 degrees): the rule the other extractors' kinds use.
SWITCH_PX = (240.0, 100.0, 40.0, 16.0)
LOD_FOCAL_PX = 540.0 / math.tan(math.pi / 6)

#: Node names that are no part of the standing building: effects, lights, shadows, collision.
_SKIP = re.compile(r"flash|smoke|fire|halo|glow|shadow|collision|_light|light_|lamp", re.I)
_LOD_STATE = re.compile(r"^(\d)(\d)")
#: Unknown models and models with nothing drawn: their colour.
GREY = (0.5, 0.5, 0.5)


@dataclass
class Prim:
    v: np.ndarray  # (n, 3) in the model's frame
    f: np.ndarray  # (m, 3), counter-clockwise outside
    uv: np.ndarray | None
    slot: int  # the material (`textures.Materials` slot), -1 none


def kind_distances(size: float, shapes: int) -> list[float]:
    """Where each shape but the last hands over to the next, for a model `size` metres across."""
    return [round(float(size * LOD_FOCAL_PX / SWITCH_PX[min(i, len(SWITCH_PX) - 1)]), 2) for i in range(shapes - 1)]


def lod_state(line: list) -> tuple[int | None, int]:
    """A node's (level of detail, state) from the first of its names (itself, then its parents) that starts with two
    digits; (None, 0) when none does."""
    for n in line:
        m = _LOD_STATE.match(n.name or "")
        if m:
            return int(m.group(1)), int(m.group(2))
    return None, 0


def _lineage(n):
    while n is not None:
        yield n
        n = n.parent


def model_shapes(model: mgm.Model, mats=None) -> list[list[Prim]]:
    """The model's intact shapes, finest first, in its own frame (x front, y up, z right, metres)."""
    anim, shown = mgm.pose(model, {})
    world = mgm.world_matrices(model, anim)
    cache: dict = {}
    levels: dict[int, list[Prim]] = {}
    shared: list[Prim] = []
    for n in model.nodes:
        if n.helper or n.chunk is None or not n.ni or n.chunk.bones:
            continue
        line = list(_lineage(n))
        if any(not shown.get(id(x), True) for x in line) or any(_SKIP.search(x.name or "") for x in line):
            continue
        lod, state = lod_state(line)
        if state:
            continue
        mesh = mgm.node_mesh(model, n, cache, uv=mats is not None)
        if mesh is None:
            continue
        v = (np.c_[mesh[0], np.ones(len(mesh[0]))] @ world[id(n)])[:, :3]
        f = np.asarray(mesh[1])[:, ::-1]  # the game's front faces are clockwise
        uv, slot = None, -1
        if mats is not None:
            slot = mats.slot(n.chunk.material, n.chunk.textures)
            uv = mesh[2]
        p = Prim(v.astype(np.float32), f.astype(np.int64), None if uv is None else uv.astype(np.float32), slot)
        (shared if lod is None else levels.setdefault(lod, [])).append(p)
    if not levels:
        return [shared] if shared else []
    return [shared + levels[k] for k in sorted(levels)]


class ObjectModels:
    """The install's object models (`graphics/**.mgm` in `Graphics*.gtp`), read once each, with their materials."""

    def __init__(self, root: Path | None, textured: bool = True, entries: dict | None = None):
        self.root = Path(root) if root is not None else None
        self.entries: dict[str, Entry] = dict(entries or {})
        if entries is None and self.root is not None:
            for archive in sorted((self.root / "data").glob("*.gtp")):
                if not archive.name.lower().startswith("graphics"):
                    continue
                for e in read_table(archive):
                    n = e.name.strip("/")
                    if n.endswith(".mgm"):
                        self.entries.setdefault(n, e)
        self.textured = textured
        self.index = None
        self.images: dict = {}  # shared by every model's Materials: an atlas is decoded once
        self.mats: dict[str, object] = {}
        self._shapes: dict[str, list] = {}
        self.missing: list[str] = []
        self.failed: list[str] = []

    def _materials(self, path: str):
        if not self.textured:
            return None
        from . import textures as tx

        if self.index is None:
            self.index = tx.index_for(self.root) if self.root is not None else tx.TextureIndex()
        parts = path.split("/")
        folder = parts[1] if len(parts) > 2 else ""
        unit = parts[-1].rsplit(".", 1)[0]
        m = tx.Materials(folder, unit, self.index, images=self.images)
        self.mats[path] = m
        return m

    def shapes(self, path: str) -> list[list[Prim]]:
        if path in self._shapes:
            return self._shapes[path]
        out: list = []
        e = self.entries.get(path)
        if e is None:
            self.missing.append(path)
        else:
            try:
                out = model_shapes(mgm.read(e.read()), self._materials(path))
            except Exception as err:  # noqa: BLE001 - one model never stops the level
                self.failed.append(f"{path}: {type(err).__name__}: {err}")
                out = []
        self._shapes[path] = out
        return out


_PARSED: dict[str, tpl.Objects] = {}


def load_objects(paths: list[Path], limits: tuple[float, float, float, float], log=None) -> tuple[tpl.Objects, dict]:
    """The objects of the map's templates: each template kept when at least MIN_INSIDE of its objects lie inside
    `limits` (min x, min z, max x, max z), then only the objects inside, copies shared by templates once."""
    kept, info = [], {"templates": [], "notTheMap": [], "outside": 0, "duplicates": 0}
    for p in paths:
        key = str(Path(p).resolve())
        if key not in _PARSED:
            try:
                _PARSED[key] = tpl.read_group(p)
            except OSError as e:
                info.setdefault("unreadable", []).append(f"{Path(p).name}: {e}")
                continue
        objs = _PARSED[key]
        if not len(objs):
            continue
        share = tpl.inside_share(objs, limits)
        if share < MIN_INSIDE:
            info["notTheMap"].append({"template": Path(p).name, "inside": round(share, 3)})
            continue
        within = tpl.inside(objs, limits)
        info["outside"] += int((~within).sum())
        kept.append(objs.take(within))
        info["templates"].append({"template": Path(p).name, "objects": int(within.sum())})
    objs, dropped = tpl.dedupe(tpl.concat(kept))
    info["duplicates"] = dropped
    return objs, info


def _colour_material(colour, name: str) -> dict:
    return {"name": name, "pbrMetallicRoughness": {"baseColorFactor": [round(float(c), 4) for c in colour] + [1.0],
                                                   "metallicFactor": 0.0, "roughnessFactor": 1.0}}


def _fit_images(pixels: dict, budget: int) -> dict:
    """Encodes the images (key[1] their alpha mode), halving the largest until all fit `budget` bytes."""
    from . import textures as tx

    pixels = dict(pixels)
    enc = {k: tx.encode(img, k[1]) for k, img in pixels.items()}
    while enc and sum(len(b) for b, _ in enc.values()) > budget:
        k = max(enc, key=lambda x: len(enc[x][0]))
        if max(pixels[k].shape[:2]) <= 64:
            break
        pixels[k] = tx.halve(pixels[k])
        enc[k] = tx.encode(pixels[k], k[1])
    return enc


def yaw_quaternions(phi: np.ndarray) -> np.ndarray:
    """Right-handed turns of `phi` radians about +y (x towards -z) as quaternions x y z w."""
    h = np.asarray(phi, np.float64) / 2
    return np.stack([np.zeros_like(h), np.sin(h), np.zeros_like(h), np.cos(h)], 1)


def make_kinds(objs: tpl.Objects, models: ObjectModels, horizontal, ground, image_budget: int = LEVEL_IMAGE_BUDGET,
               log=None) -> tuple[list[Kind], dict, dict]:
    """The objects as kinds. `horizontal(x, z)` gives the level's (X, Z) of game positions, `ground(x, z)` the
    level's height of the ground there. Returns (kinds, images by key, counts)."""
    counts = {"objects": 0, "kinds": 0, "trianglesFinest": 0, "trianglesCoarsest": 0, "shapes": 0,
              "notDrawn": 0, "damagedInTemplates": 0}
    if not len(objs):
        return [], {}, counts
    x, z = objs.pos[:, 0], objs.pos[:, 2]
    px, pz = horizontal(x, z)
    nx, nz = horizontal(x + 1.0, z)
    # the level's turn of the game's north there (+y up); the model's front at YOri degrees east of it
    north = np.arctan2(-(np.asarray(nz) - pz), np.asarray(nx) - px)
    phi = north - np.radians(objs.ori[:, 1])
    y = ground(x, z)
    pos = np.stack([np.asarray(px, np.float64), np.asarray(y, np.float64), np.asarray(pz, np.float64)], 1)
    quats = yaw_quaternions(phi)
    order = np.argsort(objs.model, kind="stable")
    bounds = np.flatnonzero(np.diff(objs.model[order])) + 1
    groups = np.split(order, bounds)
    kinds: list[Kind] = []
    pixels: dict = {}
    for gi, idx in enumerate(groups):
        path = objs.path(idx[0])
        if log and gi and gi % 100 == 0:
            log(f"  {gi:,} of {len(groups):,} object models read")
        shapes = models.shapes(path)
        if not shapes:
            counts["notDrawn"] += len(idx)
            continue
        mats = models.mats.get(path)
        out_shapes = []
        tris = []
        for shape in shapes:
            prims = []
            for p in shape:
                prims.append(_prim(p, mats, pixels))
            out_shapes.append(prims)
            tris.append(int(sum(len(p.f) for p in shape)))
        v0 = np.concatenate([p.v for p in shapes[0]])
        lo, hi = v0.min(0), v0.max(0)
        name = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        family = objs.kind[idx[0]]
        extras = {"kind": name, "family": "buildings", "source": str(family),
                  "levels": [f"lod{i}" for i in range(len(out_shapes))], "triangles": tris, "count": int(len(idx)),
                  "height": round(float(max(hi[1], 0.0)), 3)}
        if len(out_shapes) > 1:
            extras["lodDistances"] = kind_distances(float(np.linalg.norm(hi - lo)), len(out_shapes))
        extras["drawAs"] = "structure"
        kinds.append(Kind(f"props:{name}", out_shapes, pos[idx].astype(np.float32), quats[idx].astype(np.float32),
                          np.ones((len(idx), 3), np.float32), extras))
        counts["objects"] += int(len(idx))
        counts["kinds"] += 1
        counts["shapes"] += len(out_shapes)
        counts["trianglesFinest"] += tris[0] * len(idx)
        counts["trianglesCoarsest"] += tris[-1] * len(idx)
        counts["damagedInTemplates"] += int((objs.damaged[idx] > 0).sum())
    images = _fit_images(pixels, image_budget) if pixels else {}
    keys = {k: f"{k[0]}|{k[1]}" for k in images}
    for kind in kinds:
        for shape in kind.shapes:
            for p in shape:
                if isinstance(p.image, tuple):
                    p.image = keys.get(p.image)
    counts["images"] = len(images)
    counts["imageBytes"] = int(sum(len(b) for b, _ in images.values()))
    return kinds, {keys[k]: v for k, v in images.items()}, counts


def _prim(p: Prim, mats, pixels: dict) -> KindPrim:
    from . import textures as tx

    m = mats.resolve(p.slot, KIND_IMAGE_SIDE) if (mats is not None and 0 <= p.slot < len(mats.items)) else None
    if m is not None and m.textured and p.uv is not None:
        key = (m.entry.name, m.alpha)
        if key not in pixels:
            pixels[key] = tx.glass_image(m.image) if m.alpha == "BLEND" else m.image
        rgb = tx.sample_colours(m.image, p.uv.astype(np.float64))
        a = m.opacity if m.alpha == "BLEND" else 1.0
        col = np.c_[np.clip(np.round(rgb * 255), 0, 255), np.full(len(p.v), round(255 * a))].astype(np.uint8)
        mat = {"name": f"{m.shader}:{tx.stem(m.texture)}",
               "pbrMetallicRoughness": {"baseColorFactor": [1.0, 1.0, 1.0, 1.0], "metallicFactor": 0.0,
                                        "roughnessFactor": 1.0}}
        if m.alpha == "MASK":
            mat.update(alphaMode="MASK", alphaCutoff=0.5, doubleSided=True)
        elif m.alpha == "BLEND":
            mat.update(alphaMode="BLEND", doubleSided=True)
        return KindPrim(p.v, p.f, col, mat, p.uv, key)
    colour = m.colour if m is not None else GREY
    col = np.tile(np.r_[np.clip(np.round(np.asarray(colour) * 255), 0, 255), 255].astype(np.uint8), (len(p.v), 1))
    name = f"{m.shader}:{tx.stem(m.texture) or '-'}:colour" if m is not None else "colour"
    return KindPrim(p.v, p.f, col, _colour_material(colour, name))


__all__ = ["KIND_IMAGE_SIDE", "LEVEL_IMAGE_BUDGET", "ObjectModels", "Prim", "kind_distances", "load_objects",
           "lod_state", "make_kinds", "model_shapes", "yaw_quaternions"]
