"""
A local model pack and catalogue in 3DHeat's formats, shared by the `models` and `catalog` commands.

Model pack: a folder with `model-pack.json` (`{format: "3dheat-model-pack", version: 1, game, gameBuild, source,
units: {<unit id>: {file, name, names, displayName, kind, type, domain, key, aliases, parts, box, joints, pivots,
length, width, height, tris, gear}}}`; `name` is the real vehicle's name, the same in every game's pack) and one
`.glb` per unit. A unit's file has a root node `unit` (extras: the index entry) with children `lod0`, `lod1`,
`lod2` (full, coarse, far), each holding one mesh node per part: `hull`, `gear` (an aircraft's retractable landing
gear, posed down, extras {retract: true, pivot}; a ground unit's wheels and tracks), `turret` (extras {joint: "yaw",
pivot}), `gun` (extras {joint: "pitch", pivot, parent}), `aerial` (a ground unit's radio aerials: drawn, left out of
its size) and `rotor.N` (a propeller: extras {spin: "rotor", pivot, axis, diameter}); and an optional child `dm` with
one node per hit region, `dm:<name>`, extras {part, group} and, for an armoured vehicle, `mm` (the thickness the game
counts, millimetres of armour steel).
Positions are float32 metres in the viewer's figure frame (x forward, y up, z right) about the unit's own origin.

Catalogue: `catalog.json` (`{format: "3dheat-catalog", version: 1, game, gameBuild, source, items: [{id, kind,
name, class, nation, key, aliases, model}]}`). `key` is the real-world name of the vehicle (like "Bf 109 G-6"),
which lets one game's unit be drawn with another game's model of the same real vehicle.

Everything written here stays on this machine: the files are made from the user's own installation.
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
from pathlib import Path

import numpy as np

PACK_FORMAT = "3dheat-model-pack"
#: A unit file's own version (asset.extras.version): 3 = lod0 normal and metal/roughness maps, summer/winter
#: looks as KHR_materials_variants; 2 = per-material primitives with base-colour textures, UVs and material colours
#: (COLOR_0); 1 = positions only.
UNIT_VERSION = 3
#: A ground vehicle's two looks (KHR_materials_variants): the summer paint it is drawn in, and its winter paint.
VARIANTS = [{"name": "summer", "extras": {"default": True, "label": "Summer", "env": "summer", "source": "location"}},
            {"name": "winter", "extras": {"label": "Winter", "env": "winter", "source": "location"}}]
CATALOG_FORMAT = "3dheat-catalog"
PARTS = ("hull", "aerial", "gear", "turret", "gun", "rotor")
#: Triangles of a level the game does not have, made by simplifying the level before it (coarse, far), by domain.
#: The full level is always the game's finest whole; see `models.pick_lods`.
BUDGET = {"ground": (None, 12000, 1500), "air": (None, 12000, 1500), "sea": (None, 30000, 4000)}
#: The viewer packs a part's positions in 16 bits and its indices in u16: a part holds at most this many vertices. A
#: static part over it (`hull`, `aerial`, `gear`) is split in pieces `hull`, `hull.2`, ... that the viewer draws alike;
#: a jointed one (turret, gun, rotor) is simplified just enough.
VERT_CAP = 65000


def norm_key(s: str) -> str:
    """A real-vehicle key as compared across games: lower case, letters and digits only ("Bf 109 G-6" -> "bf109g6")."""
    return re.sub(r"[^a-z0-9]", "", s.lower())


#: A posed vertex with material information is a row (x, y, z, u, v, material): `u, v` its base-colour UV, `material`
#: its slot in the unit's `textures.Materials`; a negative slot -(k + 1) is material k drawn in its colour only (no
#: UVs: a level simplified here). Rows of three are positions only.
ATTR_COLS = 6


def pos(v: np.ndarray) -> np.ndarray:
    """The positions of posed vertices, with or without their material columns."""
    return v[:, :3]


def weld(v: np.ndarray, f: np.ndarray, step: float = 1e-4) -> tuple[np.ndarray, np.ndarray]:
    """Joins vertices closer than `step` (and, for textured vertices, of the same UV and material), drops degenerate
    triangles and unused vertices."""
    v = np.asarray(v, np.float64)
    f = np.asarray(f, np.int64).reshape(-1, 3)
    if not len(f):
        return np.zeros((0, v.shape[1] if v.ndim == 2 else 3), np.float32), np.zeros((0, 3), np.int64)
    q = np.round(v[:, :3] / step).astype(np.int64)
    if v.shape[1] > 3:
        # a textured vertex (x, y, z, u, v, material): joined only with one of the same UV and material, so the
        # seams of the texture stay
        q = np.c_[q, np.round(v[:, 3:5] / 1e-4).astype(np.int64), np.round(v[:, 5:]).astype(np.int64)]
    _, first, inv = np.unique(q, axis=0, return_index=True, return_inverse=True)
    f2 = inv.reshape(-1)[f]
    ok = (f2[:, 0] != f2[:, 1]) & (f2[:, 1] != f2[:, 2]) & (f2[:, 0] != f2[:, 2])
    f2 = f2[ok]
    used, inv2 = np.unique(f2, return_inverse=True)
    return v[first][used].astype(np.float32), inv2.reshape(-1, 3)


def tris(parts: dict) -> int:
    return sum(len(f) for _, f in parts.values())


#: An aircraft's landing gear at most this share of a level's triangles.
GEAR_SHARE = 0.12


def _weight(name: str) -> float:
    base = name.split(".")[0]
    return {"gun": 3.0, "turret": 1.5, "rotor": 2.0, "aerial": 1.0}.get(base, 0.0)


def simplify(parts: dict, budget: int, domain: str = "") -> dict:
    """Quadric simplification of the parts to `budget` triangles in all; guns and rotors keep more of theirs, an
    aircraft's landing gear at most `GEAR_SHARE` of them."""
    total = tris(parts)
    if total <= budget:
        return parts
    ratio = budget / total
    keep = {n: min(len(f), int(len(f) * min(1.0, ratio * _weight(n)))) for n, (_, f) in parts.items() if _weight(n)}
    if domain == "air" and "gear" in parts:
        keep["gear"] = min(len(parts["gear"][1]), int(budget * GEAR_SHARE))
    rest = sum(len(f) for n, (_, f) in parts.items() if n not in keep)
    rest_ratio = max(0.002, (budget - sum(keep.values())) / rest) if rest else 1.0
    out = {}
    for name, (v, f) in parts.items():
        want = max(12, keep.get(name, int(len(f) * rest_ratio)))
        if len(f) <= want:
            out[name] = (v, f)
            continue
        if v.shape[1] > 3:
            out[name] = _reduce_by_material(v, f, want)
            continue
        out[name] = _reduce(v, f, want)
    return out


def _reduce(v: np.ndarray, f: np.ndarray, want: int) -> tuple[np.ndarray, np.ndarray]:
    """One mesh of positions simplified to about `want` triangles."""
    import fast_simplification

    lo, hi = v.min(0), v.max(0)
    pad = 0.01 * float((hi - lo).max()) + 1e-3
    try:
        v2, f2 = fast_simplification.simplify(np.asarray(v, np.float64), np.asarray(f, np.int64),
                                              target_reduction=1 - want / len(f), agg=5)
    except Exception:  # noqa: BLE001
        return v, f
    if not len(f2):
        return v, f
    bad = ~((v2 >= lo - pad) & (v2 <= hi + pad)).all(1)
    if bad.any():
        f2 = f2[~bad[f2].any(1)]
    v2, f2 = weld(v2, f2, 1e-5)
    if len(f2) > want * 1.25:
        v2, f2 = cull_small(v2, f2, want)
    return v2, f2


def _reduce_by_material(v: np.ndarray, f: np.ndarray, want: int) -> tuple[np.ndarray, np.ndarray]:
    """Textured vertices simplified each material on its own, in proportion; a simplified material keeps its colour
    but not its UVs (slot -(k + 1)), one small enough to keep stays as it is, textured."""
    f = np.asarray(f, np.int64)
    slot = np.round(v[f[:, 0], 5]).astype(np.int64)
    pieces = []
    for s in np.unique(slot):
        fs = f[slot == s]
        used, inv = np.unique(fs, return_inverse=True)
        vv, ff = v[used], inv.reshape(-1, 3)
        w = max(12, int(len(ff) * want / len(f)))
        if len(ff) <= w:
            pieces.append((vv, ff))
            continue
        v2, f2 = _reduce(np.asarray(vv[:, :3], np.float64), ff, w)
        if v2.shape[1] > 3:
            pieces.append((v2, f2))
            continue
        colour_only = -(int(s) + 1) if s >= 0 else int(s)
        pieces.append((np.c_[v2, np.zeros((len(v2), 2)), np.full(len(v2), colour_only)], f2))
    return _merge(pieces)


def unique_faces(f: np.ndarray) -> np.ndarray:
    """Each triangle once, each as it was wound."""
    if not len(f):
        return f
    _, first = np.unique(np.sort(f, 1), axis=0, return_index=True)
    return f[np.sort(first)]


def cull_small(v: np.ndarray, f: np.ndarray, want: int) -> tuple[np.ndarray, np.ndarray]:
    """Vertex clustering where quadric simplification stalls: vertices are joined on a grid whose cell grows until
    `want` triangles are left."""
    if len(f) <= want:
        return v, f
    whole = float(np.linalg.norm(v[:, :3].max(0) - v[:, :3].min(0))) or 1.0
    lo_s, hi_s = whole / 4000, whole / 8
    best = None
    for _ in range(14):
        step = (lo_s * hi_s) ** 0.5
        v2, f2 = weld(v, f, step)
        if len(f2) > want:
            f2 = unique_faces(f2)
        if len(f2) > want:
            lo_s = step
        else:
            hi_s = step
            best = (v2, f2)
    if best is None:
        best = weld(v, f, hi_s)
    v2, f2 = best
    return weld(v2, f2, 1e-6)


def _part_order(name: str) -> tuple:
    base, _, num = name.partition(".")
    return (PARTS.index(base) if base in PARTS else 9, int(num) if num.isdigit() else 0)


class _Bin:
    def __init__(self):
        self.chunks: list[bytes] = []
        self.size = 0
        self.views: list[dict] = []
        self.accessors: list[dict] = []

    def add(self, data: bytes, target: int | None) -> int:
        pad = (-self.size) % 4
        if pad:
            self.chunks.append(b"\0" * pad)
            self.size += pad
        view = {"buffer": 0, "byteOffset": self.size, "byteLength": len(data)}
        if target is not None:
            view["target"] = target
        self.views.append(view)
        self.chunks.append(data)
        self.size += len(data)
        return len(self.views) - 1

    def attr(self, data: bytes, count: int, kind: str, component: int, normalized: bool = False) -> int:
        self.accessors.append({"bufferView": self.add(data, 34962), "componentType": component, "count": count,
                               "type": kind, **({"normalized": True} if normalized else {})})
        return len(self.accessors) - 1

    def prim(self, v: np.ndarray, f: np.ndarray) -> dict:
        return self.mesh(v, f)["primitives"][0]

    def mesh(self, v: np.ndarray, f: np.ndarray) -> dict:
        v = np.ascontiguousarray(v, np.float32)
        pv = self.add(v.tobytes(), 34962)
        self.accessors.append({"bufferView": pv, "componentType": 5126, "count": len(v), "type": "VEC3",
                               "min": v.min(0).tolist(), "max": v.max(0).tolist()})
        pa = len(self.accessors) - 1
        idx = np.ascontiguousarray(np.asarray(f).reshape(-1), np.uint16 if len(v) < 65536 else np.uint32)
        iv = self.add(idx.tobytes(), 34963)
        self.accessors.append({"bufferView": iv, "componentType": 5123 if idx.dtype == np.uint16 else 5125,
                               "count": len(idx), "type": "SCALAR"})
        return {"primitives": [{"attributes": {"POSITION": pa}, "indices": len(self.accessors) - 1, "mode": 4}]}


def fit_parts(pieces: dict) -> tuple[dict, bool]:
    """Part -> list of (verts, faces) pieces (one per model node) as part -> merged (verts, faces), each part welded
    and under `VERT_CAP` vertices: a static part over it split in pieces (`hull`, `hull.2`, ...; `gear.2` keeps the
    gear's extras), a jointed one simplified just enough. Returns the parts and whether anything was simplified."""
    out: dict = {}
    cut = False
    for name, ps in pieces.items():
        ps = [weld(v, f) for v, f in ps]
        ps = [(v, f) for v, f in ps if len(f)]
        if not ps:
            continue
        whole = weld(*_merge(ps))
        if len(whole[0]) <= VERT_CAP:
            out[name] = whole
            continue
        base = name.split(".")[0]
        if base in ("hull", "aerial", "gear"):
            for k, g in enumerate(_groups(ps, VERT_CAP)):
                nm = name if k == 0 else (f"{base}.{k + 1}" if "." not in name else f"{name}_{k + 1}")
                while k and (nm in pieces or nm in out):
                    nm = f"{nm}_{k + 1}"
                out[nm] = _merge(g)
            continue
        v, f = whole
        for _ in range(6):
            if len(v) <= VERT_CAP:
                break
            v2, f2 = simplify({name: (v, f)}, int(len(f) * VERT_CAP / len(v) * 0.9))[name]
            cut = True
            if len(v2) >= len(v):
                break
            v, f = v2, f2
        step = float(np.linalg.norm(v[:, :3].max(0) - v[:, :3].min(0))) / 4096 if len(v) else 1.0
        while len(v) > VERT_CAP:
            v, f = weld(v, f, step)  # last resort: corners snapped to a grid, finer first
            step *= 2
            cut = True
        out[name] = (v, f)
    return out, cut


def _merge(items: list) -> tuple[np.ndarray, np.ndarray]:
    vs, fs, at = [], [], 0
    cols = max((np.asarray(v).shape[1] for v, _ in items), default=3)
    for v, f in items:
        v = np.asarray(v, np.float32)
        if v.shape[1] < cols:
            # positions among textured vertices: drawn in a neutral colour (material slot -1 has none: grey)
            v = np.c_[v, np.zeros((len(v), 2), np.float32), np.full((len(v), 1), -1e6, np.float32)]
        vs.append(v)
        fs.append(np.asarray(f, np.int64).reshape(-1, 3) + at)
        at += len(v)
    if not vs:
        return np.zeros((0, 3), np.float32), np.zeros((0, 3), np.int64)
    return np.concatenate(vs), np.concatenate(fs)


def _groups(pieces: list, cap: int) -> list:
    """Pieces (verts, faces) in groups of at most `cap` vertices each; a piece over it is cut by its faces."""
    out, cur, n = [], [], 0
    for v, f in pieces:
        if len(v) > cap:
            # cut across its longest side, so each piece uses few vertices beyond its own faces'
            c = v[f][:, :, :3].mean(1)
            f = f[np.argsort(c[:, int(np.argmax(np.ptp(v[:, :3], 0)))], kind="stable")]
            k = 0
            while k < len(f):
                # as many faces as keep the vertices they use under the cap
                j = min(len(f), k + int(cap * 1.8))
                used = np.unique(f[k:j])
                while len(used) > cap and j - k > 1:
                    j = k + max(1, int((j - k) * 0.85))
                    used = np.unique(f[k:j])
                out.append([(v[used], np.searchsorted(used, f[k:j]).astype(np.int64).reshape(-1, 3))])
                k = j
            continue
        if n + len(v) > cap and cur:
            out.append(cur)
            cur, n = [], 0
        cur.append((v, f))
        n += len(v)
    if cur:
        out.append(cur)
    return out


def part_extras(part: str, pivots: dict, joints: dict) -> dict | None:
    if part in joints:
        return joints[part]
    if part.startswith("gear.") and "gear" in pivots:
        # a piece of a split landing gear folds with the rest of it
        return {"retract": True, "pivot": pivots["gear"]}
    if part == "turret" and "turret" in pivots:
        return {"joint": "yaw", "pivot": pivots["turret"]}
    if part == "gun" and "gun" in pivots:
        return {"joint": "pitch", "pivot": pivots["gun"], "parent": "turret" if "turret" in pivots else None}
    if part == "gear" and "gear" in pivots:
        return {"retract": True, "pivot": pivots["gear"]}
    return None


class _Looks:
    """A unit's glTF materials, textures and images from its `textures.Materials`, made as the parts use them: each
    material once, each image once (shared by every level), the images shrunk until the unit stays within
    `UNIT_IMAGE_BUDGET`. The finest level's materials also carry their normal and metal/roughness images
    (`UNIT_MAP_BUDGET`); a material with a winter look gets a second material for it (`VARIANTS`), its images
    within another UNIT_IMAGE_BUDGET."""

    NONE = -100000  # a slot at or below it: no material information (grey)

    def __init__(self, mats, lods: list[dict]):
        from . import textures as tx

        self.tx = tx
        self.mats = mats
        self.materials: list[dict] = []
        self.textures: list[dict] = []
        self.images: list[dict] = []
        self.by_key: dict = {}
        self.tex_of: dict = {}
        self.variants = False  # a primitive maps a winter look
        used = set()
        used0 = set()
        for i, lod in enumerate(lods):
            for v, f in lod.values():
                if v.shape[1] > 3 and len(f):
                    got = {int(round(x)) for x in np.unique(v[np.asarray(f)[:, 0], 5])}
                    used.update(got)
                    if i == 0:
                        used0.update(got)
        self.pixels: dict = {}  # (entry name, alpha) -> rgba, shrunk to the budget
        for k in sorted(used):
            base = k if k >= 0 else -k - 1
            if k <= self.NONE or base >= len(mats.items):
                continue
            m = mats.resolve(base)
            if m.textured and k >= 0:
                key = (m.entry.name, m.alpha)
                if key not in self.pixels:
                    self.pixels[key] = tx.glass_image(m.image) if m.alpha == "BLEND" else m.image
        self.encoded = self._fit(self.pixels, tx.UNIT_IMAGE_BUDGET)
        # the winter looks: their own images, their own budget
        winter: dict = {}
        for k in sorted(used):
            if (0 <= k < len(mats.items) and mats.resolve(k).textured and mats.items[k].winter is not None
                    and mats.items[k].alpha == "OPAQUE"):
                img = mats.winter_image(k)
                if img is not None:
                    winter[("winter", mats.items[k].winter.name)] = img
        self.encoded.update(self._fit(winter, tx.UNIT_IMAGE_BUDGET))
        # the finest level's maps
        self.maps_of: dict = {}  # slot -> (normal key or None, metal/roughness key or None)
        maps: dict = {}
        for k in sorted(used0):
            if 0 <= k < len(mats.items) and mats.resolve(k).textured:
                normal, mr = mats.maps(k)
                nk = ("normal", mats.items[k].bump.lower()) if normal is not None else None
                mk = ("mr", mats.items[k].entry.name) if mr is not None else None
                for key, img in ((nk, normal), (mk, mr)):
                    if key is not None:
                        maps.setdefault(key, img)
                if nk or mk:
                    self.maps_of[k] = (nk, mk)
        self.encoded.update(self._fit(maps, tx.UNIT_MAP_BUDGET, tx.MAP_QUALITY))

    def _fit(self, pixels: dict, budget: int, quality: int | None = None) -> dict:
        """Encodes images (key[1] their alpha mode; maps opaque), halving the largest until they fit `budget`."""
        pixels = dict(pixels)
        alpha = lambda key: key[1] if key[0] not in ("normal", "mr", "winter") else "OPAQUE"  # noqa: E731
        q = quality or self.tx.JPEG_QUALITY
        enc = {key: self.tx.encode(img, alpha(key), q) for key, img in pixels.items()}
        while sum(len(b) for b, _ in enc.values()) > budget:
            key = max(enc, key=lambda x: len(enc[x][0]))
            if max(pixels[key].shape[:2]) <= 128:
                break
            pixels[key] = self.tx.halve(pixels[key])
            enc[key] = self.tx.encode(pixels[key], alpha(key), q)
        return enc

    def _texture(self, key, b: "_Bin") -> int:
        if key not in self.tex_of:
            data, mime = self.encoded[key]
            self.images.append({"bufferView": b.add(data, None), "mimeType": mime})
            self.textures.append({"source": len(self.images) - 1, "sampler": 0})
            self.tex_of[key] = len(self.textures) - 1
        return self.tex_of[key]

    def material(self, k: int, b: "_Bin", maps: bool = False, winter: bool = False) -> tuple[int, bool, "object"]:
        """glTF material index for slot `k`, whether it draws a texture, and the Material (or None); `maps`: with its
        normal and metal/roughness images (the finest level), `winter`: its winter look."""
        maps = bool(maps and k in self.maps_of)
        ck = (k, maps, winter)
        if ck in self.by_key:
            return self.by_key[ck]
        base = k if k >= 0 else -k - 1
        m = self.mats.resolve(base) if (k > self.NONE and base < len(self.mats.items)) else None
        textured = bool(m is not None and m.textured and k >= 0)
        if m is None:
            colour, opacity, alpha, kind, name = (0.5, 0.5, 0.5), 1.0, "OPAQUE", None, "none"
        else:
            colour, alpha, kind = m.colour, m.alpha, m.kind
            opacity = m.opacity if alpha == "BLEND" else 1.0
            if not m.textured and kind == "glass":
                colour, opacity = (0.35, 0.42, 0.45), 0.35
            name = f"{m.shader}:{self.tx.stem(m.texture) or '-'}" + ("" if textured else ":colour")
        pbr: dict = {"metallicFactor": 0.0, "roughnessFactor": 1.0}
        mat: dict = {"name": name, "pbrMetallicRoughness": pbr}
        if textured:
            key = ("winter", m.winter.name) if winter else (m.entry.name, m.alpha)
            pbr["baseColorFactor"] = [1.0, 1.0, 1.0, 1.0]
            pbr["baseColorTexture"] = {"index": self._texture(key, b)}
            if winter:
                name += ":winter"
            if maps:
                nk, mk = self.maps_of[k]
                if nk is not None:
                    mat["normalTexture"] = {"index": self._texture(nk, b), "texCoord": 0, "scale": 1.0}
                if mk is not None:
                    pbr["metallicRoughnessTexture"] = {"index": self._texture(mk, b)}
        else:
            pbr["baseColorFactor"] = [round(float(c), 4) for c in colour] + [round(float(opacity), 3)]
        if alpha == "MASK" and textured:
            mat.update(alphaMode="MASK", alphaCutoff=0.5, doubleSided=True)
        elif alpha == "BLEND" or opacity < 1.0:
            mat.update(alphaMode="BLEND", doubleSided=True)
        if kind:
            mat["extras"] = {"kind": kind}
        mat["name"] = name
        self.materials.append(mat)
        self.by_key[ck] = (len(self.materials) - 1, textured, m)
        return self.by_key[ck]

    def has_winter(self, m) -> bool:
        return bool(m is not None and m.textured and m.winter is not None and ("winter", m.winter.name) in self.encoded)

    def primitives(self, b: "_Bin", v: np.ndarray, f: np.ndarray, maps: bool = False) -> dict:
        """A part as one primitive per material, the largest first (a reader of primitives[0] alone still gets the
        bulk of it): POSITION, TEXCOORD_0 where textured, COLOR_0 (the material's colour under each vertex)."""
        f = np.asarray(f, np.int64)
        slot = np.round(v[f[:, 0], 5]).astype(np.int64)
        groups = sorted(np.unique(slot), key=lambda k: -int((slot == k).sum()))
        prims = []
        for k in groups:
            fs = f[slot == k]
            used, inv = np.unique(fs, return_inverse=True)
            vv = v[used]
            mi, textured, m = self.material(int(k), b, maps)
            prim = b.prim(vv[:, :3], inv.reshape(-1, 3))
            if textured:
                uv = np.ascontiguousarray(vv[:, 3:5], np.float32)
                prim["attributes"]["TEXCOORD_0"] = b.attr(uv.tobytes(), len(uv), "VEC2", 5126)
                rgb = self.tx.sample_colours(m.image, uv.astype(np.float64))
            else:
                mat = self.materials[mi]["pbrMetallicRoughness"]["baseColorFactor"]
                rgb = np.tile(np.asarray(mat[:3], np.float64), (len(vv), 1))
            a = m.opacity if (m is not None and m.alpha == "BLEND") else 1.0
            col = np.c_[np.clip(np.round(rgb * 255), 0, 255), np.full(len(vv), round(255 * a))].astype(np.uint8)
            prim["attributes"]["COLOR_0"] = b.attr(col.tobytes(), len(vv), "VEC4", 5121, normalized=True)
            prim["material"] = mi
            if textured and int(k) >= 0 and self.has_winter(m):
                wi = self.material(int(k), b, maps, winter=True)[0]
                prim["extensions"] = {"KHR_materials_variants": {"mappings": [{"material": mi, "variants": [0]},
                                                                             {"material": wi, "variants": [1]}]}}
                self.variants = True
            prims.append(prim)
        return {"primitives": prims}


def write_unit_glb(path: Path, lods: list[dict], pivots: dict, joints: dict, meta: dict, asset_extras: dict,
                   dm: list | None = None, materials=None) -> int:
    """Writes one unit; `dm` is a list of (name, verts, faces, extras); `materials` (`textures.Materials`) the
    materials the parts' vertices name (rows of six, `ATTR_COLS`). Returns the file's size."""
    b = _Bin()
    meshes: list[dict] = []
    nodes: list[dict] = [{"name": "unit", "children": [], "extras": meta}]
    looks = _Looks(materials, lods) if materials is not None else None

    def node(name: str, parent: int, v=None, f=None, extras=None, maps: bool = False) -> int:
        n: dict = {"name": name}
        if v is not None and len(f):
            if looks is not None and v.shape[1] > 3:
                meshes.append(looks.primitives(b, v, f, maps))
            else:
                meshes.append(b.mesh(v[:, :3], f))
            n["mesh"] = len(meshes) - 1
        if extras:
            n["extras"] = extras
        nodes.append(n)
        nodes[parent].setdefault("children", []).append(len(nodes) - 1)
        return len(nodes) - 1

    for k, lod in enumerate(lods):
        li = node(f"lod{k}", 0, extras={"triangles": tris(lod)})
        for part in sorted(lod, key=_part_order):
            v, f = lod[part]
            if not len(f):
                continue
            node(part, li, v, f, part_extras(part, pivots, joints), maps=k == 0)
    if dm:
        di = node("dm", 0)
        for name, v, f, ex in dm:
            node(f"dm:{name}", di, v, f, ex)
    gltf = {
        "asset": {"version": "2.0", "generator": asset_extras.get("source", ""), "extras": asset_extras},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": nodes, "meshes": meshes,
        "buffers": [{"byteLength": b.size}], "bufferViews": b.views, "accessors": b.accessors,
    }
    if looks is not None and looks.materials:
        gltf["materials"] = looks.materials
        if looks.images:
            gltf["images"] = looks.images
            gltf["textures"] = looks.textures
            gltf["samplers"] = [{"magFilter": 9729, "minFilter": 9987, "wrapS": 10497, "wrapT": 10497}]
        if looks.variants:
            gltf["extensionsUsed"] = ["KHR_materials_variants"]
            gltf["extensions"] = {"KHR_materials_variants": {"variants": VARIANTS}}
            meta["variants"] = [{"name": x["name"], "env": x["extras"]["env"], **({"default": True} if x["extras"].get("default") else {})}
                                for x in VARIANTS]
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * ((-len(js)) % 4)
    binb = b"".join(b.chunks)
    binb += b"\0" * ((-len(binb)) % 4)
    total = 12 + 8 + len(js) + 8 + len(binb)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".glb.part")
    with tmp.open("wb") as fh:
        fh.write(struct.pack("<III", 0x46546C67, 2, total))
        fh.write(struct.pack("<II", len(js), 0x4E4F534A) + js)
        fh.write(struct.pack("<II", len(binb), 0x004E4942) + binb)
    tmp.replace(path)
    return total


def write_json(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.part")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


class Pack:
    """A model pack folder: its index, kept up to date as units are written."""

    def __init__(self, folder: Path, game: str, game_build: str, source: str):
        self.folder = Path(folder)
        self.index_path = self.folder / "model-pack.json"
        self.index = {"format": PACK_FORMAT, "version": 1, "game": game, "gameBuild": game_build, "source": source,
                      "unitVersion": UNIT_VERSION, "units": {}}
        if self.index_path.is_file():
            try:
                old = json.loads(self.index_path.read_text(encoding="utf-8"))
                if old.get("format") == PACK_FORMAT and old.get("game") == game:
                    self.index["units"] = old.get("units", {})
            except (OSError, ValueError):
                pass
        self.index.update({"gameBuild": game_build, "source": source})
        self.bytes = 0

    def fresh(self, unit: str, fingerprint: str) -> bool:
        e = self.index["units"].get(unit)
        return bool(e and e.get("fingerprint") == fingerprint and e.get("source") == self.index["source"]
                    and e.get("unitVersion", 1) == UNIT_VERSION and (self.folder / e["file"]).is_file())

    def add_lods(self, unit: str, lods: list[dict], domain: str, kind: str, key: str = "", pivots: dict | None = None,
                 joints: dict | None = None, aliases: list | None = None, dm: list | None = None,
                 fingerprint: str = "", extra: dict | None = None, materials=None) -> dict:
        """Writes a unit from three ready levels ({part: (verts, faces)} each, figure frame)."""
        pivots = pivots or {}
        joints = {k: v for k, v in (joints or {}).items() if k in lods[0]}
        # the body's box: aerials (thin whips standing far above it) are drawn but not counted in its size
        body = ([v[:, :3] for p, (v, _) in lods[0].items() if not p.startswith("aerial")]
                or [v[:, :3] for v, _ in lods[0].values()])
        allv = np.concatenate(body)
        lo, hi = allv.min(0), allv.max(0)
        fname = re.sub(r"[^a-z0-9_.-]", "_", unit.lower()) + ".glb"
        retract = "gear" in pivots and "gear" in lods[0]
        meta = {
            "kind": kind, "type": kind, "domain": domain, "key": key,
            "anchor": "centre" if domain == "air" else "ground",
            "box": [round(float(x), 4) for x in (*lo, *hi)],
            "pivots": {p: v for p, v in pivots.items() if p != "gear"}, "joints": joints,
            "length": round(float(hi[0] - lo[0]), 3), "width": round(float(hi[2] - lo[2]), 3),
            "height": round(float(hi[1] - lo[1]), 3),
            "parts": sorted(lods[0], key=_part_order), "tris": [tris(x) for x in lods], "dm": len(dm or []),
        }
        if retract:
            meta["gear"] = "retract"
        if extra:
            meta.update(extra)
        root = {"unit": unit, **meta}
        size = write_unit_glb(self.folder / fname, lods, pivots, joints, root,
                              {"source": self.index["source"], "version": UNIT_VERSION, "game": self.index["game"],
                               "gameBuild": self.index["gameBuild"], "unit": unit, "scale": 1}, dm, materials)
        self.bytes += size
        entry = {**meta, "file": fname, "aliases": sorted(set(aliases or [])), "fingerprint": fingerprint,
                 "unitVersion": UNIT_VERSION, **({"variants": root["variants"]} if "variants" in root else {}),
                 "gameBuild": self.index["gameBuild"], "source": self.index["source"],
                 "sha256": hashlib.sha256((self.folder / fname).read_bytes()).hexdigest(), "bytes": size}
        # `name` is the real vehicle's name (what other games' units are matched on), `names` further names.
        display = entry.get("displayName") or entry.get("name") or ""
        entry["displayName"] = display
        entry["name"] = key or display
        entry["names"] = sorted({n for n in [display, *(extra or {}).get("names", [])] if n and n != entry["name"]})
        self.index["units"][unit] = entry
        return entry

    def save(self) -> None:
        write_json(self.index_path, self.index)


def write_catalog(path: Path, game: str, game_build: str, source: str, items: list[dict]) -> None:
    write_json(path, {"format": CATALOG_FORMAT, "version": 1, "game": game, "gameBuild": game_build,
                      "source": source, "items": sorted(items, key=lambda i: (i.get("kind", ""), i["id"]))})
