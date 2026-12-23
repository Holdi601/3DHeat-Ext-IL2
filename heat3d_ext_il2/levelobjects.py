"""
A map's buildings, bridges and airfield buildings in its level: the templates' objects (`templates.py`) drawn with
the game's own models, each model once as an instanced kind, every placement an instance.

**Kinds.** Each model the map's objects use is read once (`.mgm`, `mgm.py`, from the install's `Graphics*.gtp`,
`Locations*.gtp` and `Sky.gtp`) and written as one node `props:<model>` with `EXT_mesh_gpu_instancing`
(TRANSLATION, ROTATION, SCALE per placement) and `extras` kind, family, lods, levels, triangles, count, height,
lodDistances and drawAs "structure": the level contract the other 3DHeat extractors write.

**Levels of detail.** An object model is a family of files beside each other: `<name>.mgm` the finest, intact, and
`<L><S><name>.mgm` its level of detail L (1, 2) in state S (0 intact, 1 destroyed): `10<name>.mgm` and
`20<name>.mgm` are the coarser intact shapes, `01`, `11`, `21` the ruins. The node names inside repeat the digits
(and sometimes those of another level), so a file's nodes are all taken and the digits are read from the file
names only. Each kind's shapes are the finest file and its intact coarser files. The model's `<name>.txt` gives
`lod_error1`, `lod_error2`: a reference sphere's size (metres) whose image, once under 13 pixels, hands over to
that level; at LOD_FOCAL_PX that is lod_error * LOD_FOCAL_PX / 13 metres away (`lodDistances`). A model with one
shape only gets a coarser one by simplification (SIMPLIFIED, drawn in colour).

**Shapes.** Most building, town block and bridge nodes hold their vertices in the model's frame already, others (and
every unit's) in the node's own frame (`mgm.py`, `mgm.in_model_frame`): each node is drawn the way it is stored.

**Placement.** An object's model is turned about the vertical by its YOri (degrees from the game's north towards
its east, the model's front along its x; a bridge's span is its x as well), stands on the level's own ground (the
drawn grid's height under its origin) and is placed in the level's frame by the same conversion as the ground: in
the `enu` frame its turn also takes the local direction of the game's north there.

**Colour.** The materials' textures (a chunk names `<stem>.tga` or `.psd`) are the `.dds` of the same stem in
`graphics/<folder>/textures/` (blocks, buildings, bridges, grounds), held in the `Locations*.gtp` archives; a
summer copy (`<stem>_su.dds`) beside one is drawn on every map but a winter one, which takes the plain texture.
Images are at most KIND_IMAGE_SIDE pixels, ATLAS_IMAGE_SIDE for atlases of ATLAS_SOURCE_SIDE and more, all of them
within LEVEL_IMAGE_BUDGET bytes; materials without a readable texture take the colour the model gives, grey without.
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

#: Longest side of a kind's image (an atlas: of ATLAS_SOURCE_SIDE pixels or more in the game, ATLAS_IMAGE_SIDE), and
#: the most image bytes a level carries (the largest are halved until it fits).
KIND_IMAGE_SIDE = 512
ATLAS_IMAGE_SIDE = 1024
ATLAS_SOURCE_SIDE = 2048
LEVEL_IMAGE_BUDGET = 64_000_000
#: A template is the map's when at least this share of its objects lies inside the map's play area.
MIN_INSIDE = 0.5
#: Where a kind hands its shape over to the next coarser one: pixels on screen across (each step), seen from
#: LOD_FOCAL_PX (a 1080-pixel-high view at 60 degrees): the rule the other extractors' kinds use, for models whose
#: `.txt` gives no lod_error.
SWITCH_PX = (240.0, 100.0, 40.0, 16.0)
LOD_FOCAL_PX = 540.0 / math.tan(math.pi / 6)
#: The game's lod_error spheres hand over once under this many pixels (the `.txt` files' own comment).
LOD_ERROR_PX = 13.0
#: A one-shape model's simplified level: this share of its triangles, if that saves at least a few.
SIMPLIFIED = 0.25
SIMPLIFY_MIN = 64

#: The archives object models and their textures are in.
ARCHIVES = ("graphics", "locations", "sky")
#: Object folders (models and textures).
FOLDERS = ("graphics/blocks/", "graphics/buildings/", "graphics/bridges/", "graphics/grounds/", "graphics/blocksdetail/")
#: Node names that are no part of the standing building: effects, shadows, collision.
_SKIP = re.compile(r"(^|[_\d\s-])(flash|smoke|fire|halo|glow|shadow|collision)([_\d\s-]|$)", re.I)
_LOD_STATE = re.compile(r"^(\d)(\d)")
_LOD_ERROR = re.compile(r"^\s*lod_error(\d)\s*=\s*([-\d.]+)", re.I | re.M)
#: Unknown models and models with nothing drawn: their colour.
GREY = (0.5, 0.5, 0.5)


@dataclass
class Prim:
    v: np.ndarray  # (n, 3) in the model's frame
    f: np.ndarray  # (m, 3), counter-clockwise outside
    uv: np.ndarray | None
    slot: int  # the material (`textures.Materials` slot), -1 none
    colour: np.ndarray | None = None  # (n, 3) linear RGB: a simplified level's colours, drawn without a texture


def kind_distances(size: float, shapes: int) -> list[float]:
    """Where each shape but the last hands over to the next, for a model `size` metres across."""
    return [round(float(size * LOD_FOCAL_PX / SWITCH_PX[min(i, len(SWITCH_PX) - 1)]), 2) for i in range(shapes - 1)]


def lod_file_name(stem: str) -> tuple[int, int, str] | None:
    """(level, state, the model's own name) of a level file's stem (`10village` -> (1, 0, "village")), or None
    for a model's finest file."""
    m = _LOD_STATE.match(stem)
    if not m or len(stem) <= 2:
        return None
    return int(m.group(1)), int(m.group(2)), stem[2:]


def lod_errors(text: str) -> dict[int, float]:
    """A model `.txt`'s lod_errorN = metres, by N."""
    out = {}
    for m in _LOD_ERROR.finditer(text):
        try:
            out[int(m.group(1))] = float(m.group(2))
        except ValueError:
            pass
    return out


def lod_distances(errors: dict[int, float], levels: list[int], size: float) -> list[float]:
    """Hand-over distances to each of `levels` after the first (their level numbers): the game's lod_error where the
    `.txt` gives it, else the pixel rule; rising."""
    rule = kind_distances(size, len(levels))
    out = []
    for i, lv in enumerate(levels[1:]):
        e = errors.get(lv)
        d = e * LOD_FOCAL_PX / LOD_ERROR_PX if e and e > 0 else rule[i]
        out.append(round(float(max(d, (out[-1] * 1.01) if out else 1.0)), 2))
    return out


def _lineage(n):
    while n is not None:
        yield n
        n = n.parent


def model_shape(model: mgm.Model, mats=None) -> list[Prim]:
    """One model file's triangles in its own frame (x front, y up, z right, metres), effects left out. A node
    stored in the model's frame (`mgm.in_model_frame`: most town blocks, houses and bridges) is drawn as stored, moved
    only by its animation's pose against its rest; any other through its offset and matrices."""
    anim, shown = mgm.pose(model, {})
    world = mgm.world_matrices(model, anim)
    rest = mgm.world_matrices(model) if anim else world
    cache: dict = {}
    out: list[Prim] = []
    for n in model.nodes:
        if n.helper or n.chunk is None or not n.ni or n.chunk.bones:
            continue
        line = list(_lineage(n))
        if any(not shown.get(id(x), True) for x in line) or any(_SKIP.search(x.name or "") for x in line):
            continue
        mesh = mgm.node_mesh(model, n, cache, uv=mats is not None, offset=False)
        if mesh is None:
            continue
        h = np.c_[mesh[0], np.ones(len(mesh[0]))]
        if not mgm.in_model_frame(n, mesh[0], rest[id(n)]):
            v = (h @ n.offset @ world[id(n)])[:, :3]
        elif world[id(n)] is rest[id(n)] or np.allclose(world[id(n)], rest[id(n)]):
            v = mesh[0]
        else:
            # posed: back to the node's own frame through its rest, out again through its pose
            try:
                v = (h @ np.linalg.inv(n.offset @ rest[id(n)]) @ n.offset @ world[id(n)])[:, :3]
            except np.linalg.LinAlgError:
                v = mesh[0]
        f = np.asarray(mesh[1])[:, ::-1]  # the game's front faces are clockwise
        uv, slot = None, -1
        if mats is not None:
            slot = mats.slot(n.chunk.material, n.chunk.textures)
            uv = mesh[2]
        out.append(Prim(v.astype(np.float32), f.astype(np.int64), None if uv is None else uv.astype(np.float32), slot))
    return out


def model_shapes(model: mgm.Model, mats=None) -> list[list[Prim]]:
    """A single file's shapes (one), as `ObjectModels.shapes` gives them."""
    s = model_shape(model, mats)
    return [s] if s else []


def simplified(shape: list[Prim], colour_of) -> list[Prim] | None:
    """A coarser copy of a shape: each material's triangles cut to SIMPLIFIED of them, the colour under each vertex
    (`colour_of(prim)`: (n, 3) linear RGB) carried to the nearest kept one. None when it would save little."""
    total = sum(len(p.f) for p in shape)
    if total < SIMPLIFY_MIN:
        return None
    try:
        import fast_simplification
    except ImportError:
        return None
    out = []
    for p in shape:
        col = colour_of(p)
        if len(p.f) < 16:
            out.append(Prim(p.v, p.f, None, p.slot, col))
            continue
        try:
            v, f = fast_simplification.simplify(np.asarray(p.v, np.float32), np.asarray(p.f, np.int32),
                                                target_reduction=1.0 - SIMPLIFIED)
        except Exception:  # noqa: BLE001 - this material keeps its full shape
            v, f = p.v, p.f
        if not len(f):
            continue
        v = np.asarray(v, np.float32)
        near = _nearest(v, p.v)
        out.append(Prim(v, np.asarray(f, np.int64), None, p.slot, col[near]))
    if not out or sum(len(p.f) for p in out) > 0.8 * total:
        return None
    return out


def _nearest(points: np.ndarray, to: np.ndarray) -> np.ndarray:
    """For each point, the index of the nearest of `to` (in blocks, so memory stays small)."""
    out = np.zeros(len(points), np.int64)
    step = max(1, 2_000_000 // max(len(to), 1))
    for i in range(0, len(points), step):
        d = ((points[i:i + step, None, :] - to[None, :, :]) ** 2).sum(-1)
        out[i:i + step] = d.argmin(1)
    return out


class ObjectTextures:
    """The `.dds` files of the object folders and of the rest of `graphics/` (`textures.TextureIndex`'s interface):
    a material's texture is first the one of its stem in the model's folder's `textures/`."""

    def __init__(self, entries: dict):
        from . import textures as tx

        self.base = tx.TextureIndex(entries)
        self.by_path = self.base.by_path

    def find(self, name: str, folder: str, unit: str, near_only: bool = False):
        from . import textures as tx

        s = tx.stem(name)
        if not s or s in tx.BLANK:
            return None
        e = self.by_path.get(f"graphics/{folder}/textures/{s}.dds")
        return e if e is not None else self.base.find(name, folder, unit, near_only)


class ObjectModels:
    """The install's object models (`graphics/<folder>/*.mgm`, their level files and `.txt`), read once each, with
    their materials."""

    def __init__(self, root: Path | None, textured: bool = True, entries: dict | None = None, winter: bool = False):
        self.root = Path(root) if root is not None else None
        self.entries: dict[str, Entry] = {}
        textures: dict[str, Entry] = {}
        if entries is None and self.root is not None:
            entries = {}
            for archive in sorted((self.root / "data").glob("*.gtp")):
                if archive.name.lower().startswith(ARCHIVES):
                    for e in read_table(archive):
                        entries.setdefault(e.name.strip("/"), e)
        for n, e in (entries or {}).items():
            n = n.strip("/")
            if n.endswith(".dds") and n.startswith("graphics/"):
                textures.setdefault(n, e)
            elif n.endswith((".mgm", ".txt")) and n.startswith(FOLDERS):
                self.entries.setdefault(n, e)
        self.textured = textured
        self.winter = winter
        self.index = ObjectTextures(textures)
        self.images: dict = {}  # shared by every model's Materials: an atlas is decoded once
        self.mats: dict[str, object] = {}
        self._shapes: dict[str, tuple] = {}
        self.missing: list[str] = []
        self.failed: list[str] = []
        self.simplified = 0

    def _materials(self, path: str):
        if not self.textured:
            return None
        from . import textures as tx

        parts = path.split("/")
        folder = parts[1] if len(parts) > 2 else ""
        unit = parts[-1].rsplit(".", 1)[0]
        m = tx.Materials(folder, unit, self.index, images=self.images)
        self.mats[path] = m
        return m

    def chain(self, path: str) -> tuple[list[list[Prim]], list[str], list[float] | None]:
        """A model's shapes finest first, their level names, and the game's hand-over distances (None: the pixel
        rule); ([], [], None) for a model not in the archives or not readable."""
        if path in self._shapes:
            return self._shapes[path]
        out: tuple = ([], [], None)
        if path not in self.entries:
            self.missing.append(path)
        else:
            folder, _, file = path.rpartition("/")
            stem = file.rsplit(".", 1)[0]
            try:
                mats = self._materials(path)
                files = [(0, path)] + [(lv, f"{folder}/{lv}0{stem}.mgm") for lv in range(1, 10)
                                       if f"{folder}/{lv}0{stem}.mgm" in self.entries]
                shapes, levels = [], []
                for lv, p in files:
                    s = model_shape(mgm.read(self.entries[p].read()), mats)
                    if s:
                        shapes.append(s)
                        levels.append(lv)
                txt = self.entries.get(f"{folder}/{stem}.txt")
                errors = lod_errors(txt.read().decode("latin1", "replace")) if txt is not None else {}
                names = [f"lod{lv}" for lv in levels]
                dists = None
                if shapes:
                    v0 = np.concatenate([q.v for q in shapes[0]])
                    size = float(np.linalg.norm(v0.max(0) - v0.min(0)))
                    if len(shapes) == 1:
                        simple = simplified(shapes[0], lambda q: self.colours(path, q))
                        if simple is not None:
                            shapes.append(simple)
                            names.append("simplified")
                            levels.append(1)
                            self.simplified += 1
                    if len(shapes) > 1:
                        dists = lod_distances(errors, levels, size)
                out = (shapes, names, dists)
            except Exception as err:  # noqa: BLE001 - one model never stops the level
                self.failed.append(f"{path}: {type(err).__name__}: {err}")
        self._shapes[path] = out
        return out

    def shapes(self, path: str) -> list[list[Prim]]:
        return self.chain(path)[0]

    def material(self, path: str, slot: int):
        """The resolved material (`textures.Material`) of a model's slot, None for none; images decoded at
        ATLAS_IMAGE_SIDE (shrunk to KIND_IMAGE_SIDE for smaller sources by `make_kinds`)."""
        mats = self.mats.get(path)
        if mats is None or not 0 <= slot < len(mats.items):
            return None
        return mats.resolve(slot, ATLAS_IMAGE_SIDE)

    def image(self, path: str, slot: int):
        """(key, RGBA image, alpha mode) of a textured slot in the map's season, or None."""
        m = self.material(path, slot)
        if m is None or not m.textured:
            return None
        if self.winter and m.winter is not None:
            img = self.mats[path].winter_image(slot, ATLAS_IMAGE_SIDE)
            if img is not None:
                return (m.winter.name, m.alpha), img, m.alpha
        return (m.entry.name, m.alpha), m.image, m.alpha

    def colours(self, path: str, p: Prim) -> np.ndarray:
        """(n, 3) linear RGB under each vertex of a prim: its texture's, else its material's colour."""
        from . import textures as tx

        if p.colour is not None:
            return p.colour
        got = self.image(path, p.slot) if p.uv is not None else None
        if got is not None:
            return tx.sample_colours(got[1], p.uv.astype(np.float64))
        m = self.material(path, p.slot)
        return np.tile(np.asarray(m.colour if m is not None else GREY, np.float64), (len(p.v), 1))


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
        shapes, names, dists = models.chain(path)
        if not shapes:
            counts["notDrawn"] += len(idx)
            continue
        out_shapes = [[_prim(p, path, models, pixels) for p in shape] for shape in shapes]
        tris = [int(sum(len(p.f) for p in shape)) for shape in shapes]
        v0 = np.concatenate([p.v for p in shapes[0]])
        hi = v0.max(0)
        name = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        family = objs.kind[idx[0]]
        extras = {"kind": name, "family": "buildings", "source": str(family), "levels": names, "triangles": tris,
                  "count": int(len(idx)), "height": round(float(max(hi[1], 0.0)), 3)}
        if dists:
            extras["lodDistances"] = dists
        extras["drawAs"] = "structure"
        kinds.append(Kind(f"props:{name}", out_shapes, pos[idx].astype(np.float32), quats[idx].astype(np.float32),
                          np.ones((len(idx), 3), np.float32), extras))
        counts["objects"] += int(len(idx))
        counts["kinds"] += 1
        counts["shapes"] += len(out_shapes)
        counts["trianglesFinest"] += tris[0] * len(idx)
        counts["trianglesCoarsest"] += tris[-1] * len(idx)
        counts["damagedInTemplates"] += int((objs.damaged[idx] > 0).sum())
        if len(out_shapes) > 1:
            counts["lodChains"] = counts.get("lodChains", 0) + 1
    counts["simplifiedKinds"] = models.simplified
    images = _fit_images(_sized(pixels, models), image_budget) if pixels else {}
    keys = {k: f"{k[0]}|{k[1]}" for k in images}
    for kind in kinds:
        for shape in kind.shapes:
            for p in shape:
                if isinstance(p.image, tuple):
                    p.image = keys.get(p.image)
    counts["images"] = len(images)
    counts["imageBytes"] = int(sum(len(b) for b, _ in images.values()))
    return kinds, {keys[k]: v for k, v in images.items()}, counts


def dds_side(head: bytes) -> int:
    """The longest side of a `.dds` from its header (0 when it is none)."""
    if len(head) < 20 or head[:4] != b"DDS ":
        return 0
    import struct

    h, w = struct.unpack_from("<II", head, 12)
    return max(h, w)


def _sized(pixels: dict, models: ObjectModels) -> dict:
    """The images at KIND_IMAGE_SIDE, atlases (ATLAS_SOURCE_SIDE pixels or more in the game) at ATLAS_IMAGE_SIDE."""
    from . import textures as tx

    out = {}
    for key, img in pixels.items():
        e = models.index.by_path.get(key[0].strip("/"))
        side = ATLAS_IMAGE_SIDE if (e is not None and dds_side(e.read(32)) >= ATLAS_SOURCE_SIDE) else KIND_IMAGE_SIDE
        while max(img.shape[:2]) > side:
            img = tx.halve(img)
        out[key] = img
    return out


def _prim(p: Prim, path: str, models: ObjectModels, pixels: dict) -> KindPrim:
    from . import textures as tx

    m = models.material(path, p.slot)
    got = models.image(path, p.slot) if (p.uv is not None and p.colour is None) else None
    if got is not None:
        key, image, alpha = got
        if key not in pixels:
            pixels[key] = tx.glass_image(image) if alpha == "BLEND" else image
        rgb = tx.sample_colours(image, p.uv.astype(np.float64))
        a = m.opacity if alpha == "BLEND" else 1.0
        col = np.c_[np.clip(np.round(rgb * 255), 0, 255), np.full(len(p.v), round(255 * a))].astype(np.uint8)
        mat = {"name": f"{m.shader}:{tx.stem(m.texture)}",
               "pbrMetallicRoughness": {"baseColorFactor": [1.0, 1.0, 1.0, 1.0], "metallicFactor": 0.0,
                                        "roughnessFactor": 1.0}}
        if alpha == "MASK":
            mat.update(alphaMode="MASK", alphaCutoff=0.5, doubleSided=True)
        elif alpha == "BLEND":
            mat.update(alphaMode="BLEND", doubleSided=True)
        return KindPrim(p.v, p.f, col, mat, p.uv, key)
    if p.colour is not None:
        # a simplified level: the colour under each vertex, on a white material
        col = np.c_[np.clip(np.round(p.colour * 255), 0, 255), np.full(len(p.v), 255)].astype(np.uint8)
        return KindPrim(p.v, p.f, col, _colour_material((1.0, 1.0, 1.0), "simplified:colour"))
    colour = m.colour if m is not None else GREY
    col = np.tile(np.r_[np.clip(np.round(np.asarray(colour) * 255), 0, 255), 255].astype(np.uint8), (len(p.v), 1))
    name = f"{m.shader}:{tx.stem(m.texture) or '-'}:colour" if m is not None else "colour"
    return KindPrim(p.v, p.f, col, _colour_material(colour, name))


__all__ = ["ATLAS_IMAGE_SIDE", "KIND_IMAGE_SIDE", "LEVEL_IMAGE_BUDGET", "ObjectModels", "ObjectTextures", "Prim",
           "dds_side", "kind_distances", "load_objects", "lod_distances", "lod_errors", "lod_file_name", "make_kinds",
           "model_shape", "model_shapes", "simplified", "yaw_quaternions"]
