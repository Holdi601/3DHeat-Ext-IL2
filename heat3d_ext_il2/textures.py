"""
The base colours of IL-2 Sturmovik: Great Battles' models: which image each material draws with, read out of the
game's `.dds` files at the size the viewer needs.

Worked out from the files themselves; no game code was read or disassembled.

- A model's chunk names its shader (`Specular`, `BumpChrome`, `CanopyGlass`, ...) and up to four textures; the first
  is the base colour (`Bf109G6.tga`), the others its bump, damage and decal maps. A name stands for the `.dds` of the
  same stem: first in the unit's own `graphics/<folder>/<unit>/textures/`, then in `graphics/textures/common/`.
  `white.bmp` and `normal.bmp` are the engine's own blanks. A `!`-prefixed copy is the game's small stand-in.
- The unit's own texture (`bf109g6.dds`) is its default skin: camouflage, markings and all, laid out as one atlas.
  Its alpha holds the shine, not holes: the colour is written opaque (JPEG).
- `CanopyGlass` is glass: its `_G` texture's alpha is how much of the pane is seen (`BLEND`).
- `Transparent` and `SpecularTransparent` cut their surface out where the alpha is low (`MASK`), when their image's
  alpha is a cut-out (both clear and solid pixels); other shaders' alpha is shine, the surface opaque.
- A ground vehicle's texture with a summer copy beside it (`t34-76-43.dds` and `t34-76-43_su.dds`: the plain one is
  its winter paint) is drawn in the summer one, the look of most maps.
- The second texture is the normal map (`Bf109G6_B.tga`; `normal.bmp` none): red x, green y pointing down (DirectX
  style, checked on the game's maps: their normals are curl-free with green flipped), written +Y up as glTF has it,
  z rebuilt (a map with an empty red keeps x in alpha). The base colour's alpha (its shine, 0 matte) gives the
  roughness (1 - shine); the game has no metal maps. Read for the finest level only (`maps`), at most MAP_SIDE.
- A ground vehicle drawn in its summer copy keeps the plain one as its `winter` look (`winter_image`).
- Vertices carry their base-colour UV after position and normal (byte 24 of every rigid vertex layout); a skinned
  vertex (116 bytes: bone weights first) at byte 76.

A `.dds` is read at the largest of its own mip levels that fits the size asked for, so a 4096-pixel skin costs the
decode of a 1024-pixel one.
"""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .gtp import Entry, read_table

#: Longest side of a model image (the contract's lod0 limit) and the most image bytes one unit should carry.
MODEL_IMAGE_SIDE = 1024
UNIT_IMAGE_BUDGET = 3_000_000
#: Normal and metal/roughness images: longest side and bytes per unit (finest level only), JPEG quality.
MAP_SIDE = 512
UNIT_MAP_BUDGET = 2_000_000
MAP_QUALITY = 90
JPEG_QUALITY = 85

#: Shader -> (alpha mode, kind). Shaders not named here are opaque paint or metal.
SHADERS = {
    "canopyglass": ("BLEND", "glass"),
    "transparent": ("MASK", "decal"),
    "speculartransparent": ("MASK", None),
    "glow": ("OPAQUE", "emissive"),
    "blendangle": ("BLEND", None),
    "meshpattern": ("OPAQUE", "track"),
    "mirror": ("OPAQUE", None),
}
#: The engine's own blank textures: no image of their own.
BLANK = {"white", "normal", "black", "grey", "gray", "dummy"}


class DdsError(ValueError):
    pass


_DXT_BLOCK = {b"DXT1": 8, b"DXT2": 16, b"DXT3": 16, b"DXT4": 16, b"DXT5": 16, b"ATI1": 8, b"BC4U": 8, b"ATI2": 16,
              b"BC5U": 16}
#: DX10 formats by DXGI number: block bytes (BC1..BC7).
_DXGI_BLOCK = {71: 8, 72: 8, 74: 16, 75: 16, 77: 16, 78: 16, 80: 8, 81: 8, 83: 16, 84: 16, 95: 16, 96: 16, 98: 16,
               99: 16}


def _mip_layout(data: bytes):
    """(header length, width, height, mips, bytes of a level at (w, h)) of a DDS, or None if not understood."""
    if data[:4] != b"DDS ":
        raise DdsError("not a DDS file")
    h, w = struct.unpack_from("<II", data, 12)
    mips = max(1, struct.unpack_from("<I", data, 28)[0])
    pf_flags = struct.unpack_from("<I", data, 80)[0]
    fourcc = data[84:88]
    head = 128
    if pf_flags & 0x4:
        if fourcc == b"DX10":
            head = 148
            fmt = struct.unpack_from("<I", data, 128)[0]
            block = _DXGI_BLOCK.get(fmt)
        else:
            block = _DXT_BLOCK.get(fourcc)
        if block is None:
            return None

        def size(x, y):
            return max(1, (x + 3) // 4) * max(1, (y + 3) // 4) * block
    else:
        bits = struct.unpack_from("<I", data, 88)[0]
        if bits not in (8, 16, 24, 32):
            return None

        def size(x, y):
            return x * y * bits // 8
    return head, w, h, mips, size


def resize_bands(im, size: tuple[int, int], resample):
    """An image resized channel by channel. Pillow weights an RGBA image's colour by its alpha when it resizes,
    so where alpha is 0 the colour came out black: wrong where alpha is data (a diffuse keeps its shine there)."""
    from PIL import Image

    if im.mode != "RGBA":
        return im.resize(size, resample)
    return Image.merge("RGBA", [band.resize(size, resample) for band in im.split()])


def decode_dds(data: bytes, max_side: int = MODEL_IMAGE_SIDE) -> np.ndarray:
    """A DDS's first image as RGBA uint8 (h, w, 4), at its largest mip level no larger than `max_side` (the top level
    resized when the file has no small enough level). Raises DdsError on anything unreadable."""
    from PIL import Image

    lay = _mip_layout(data)
    level = 0
    if lay is not None:
        head, w, h, mips, size = lay
        at = head
        while level + 1 < mips and max(w, h) > max_side:
            at += size(w, h)
            w, h, level = max(1, w // 2), max(1, h // 2), level + 1
        if level and at + size(w, h) <= len(data):
            # the chosen level alone, behind a copy of the header that says so
            hdr = bytearray(data[:head])
            struct.pack_into("<II", hdr, 12, h, w)
            struct.pack_into("<I", hdr, 28, 1)
            struct.pack_into("<I", hdr, 20, size(w, h))
            data = bytes(hdr) + data[at:at + size(w, h)]
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception as e:  # noqa: BLE001 - any decoder failure is the same to the caller
        raise DdsError(f"undecodable DDS ({type(e).__name__}: {e})") from None
    im = im.convert("RGBA")
    if max(im.size) > max_side:
        s = max_side / max(im.size)
        im = resize_bands(im, (max(1, round(im.size[0] * s)), max(1, round(im.size[1] * s))), Image.LANCZOS)
    return np.asarray(im, np.uint8).copy()


def srgb_to_linear(c: np.ndarray) -> np.ndarray:
    c = np.asarray(c, np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def stem(name: str) -> str:
    """A texture name as the archives file it: lower case, no folder, no extension."""
    n = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return n.rsplit(".", 1)[0] if "." in n else n


class TextureIndex:
    """Every `.dds` under `graphics/` in the install's model and graphics archives, by lower-case path."""

    def __init__(self, entries: dict | None = None):
        self.by_path: dict[str, Entry] = dict(entries or {})
        self.by_stem: dict[str, list[str]] = {}
        for p in self.by_path:
            self.by_stem.setdefault(p.rsplit("/", 1)[-1][:-4], []).append(p)

    @classmethod
    def scan(cls, root: Path) -> "TextureIndex":
        out: dict[str, Entry] = {}
        for archive in sorted((Path(root) / "data").glob("*.gtp")):
            if not archive.name.lower().startswith(("planes", "vehicles", "ships", "graphics")):
                continue
            for e in read_table(archive):
                n = e.name.strip("/")
                if n.startswith("graphics/") and n.endswith(".dds"):
                    out.setdefault(n, e)
        return cls(out)

    def find(self, name: str, folder: str, unit: str, near_only: bool = False) -> Entry | None:
        """The `.dds` a texture name stands for: the unit's own, else the common one, else (unless `near_only`) one
        of the same name elsewhere under `graphics/`."""
        s = stem(name)
        if not s or s in BLANK:
            return None
        for p in (f"graphics/{folder}/{unit}/textures/{s}.dds", f"graphics/textures/common/{s}.dds"):
            e = self.by_path.get(p)
            if e is not None:
                return e
        if near_only:
            return None
        # elsewhere under graphics/ (another unit's folder shares it): the unit's own folder kind first
        cands = sorted(self.by_stem.get(s, []), key=lambda p: (not p.startswith(f"graphics/{folder}/"), p))
        return self.by_path[cands[0]] if cands else None


_INDEX: dict = {}


def index_for(root: Path) -> TextureIndex:
    key = str(Path(root).resolve())
    if key not in _INDEX:
        _INDEX[key] = TextureIndex.scan(Path(root))
    return _INDEX[key]


@dataclass
class Material:
    """One drawn material of a unit: what the writer turns into a glTF material."""

    shader: str
    texture: str  # the base-colour texture's name as the chunk gives it ('' for none)
    alpha: str = "OPAQUE"  # OPAQUE, MASK or BLEND
    kind: str | None = None
    entry: Entry | None = None
    image: np.ndarray | None = None  # RGBA uint8, once read
    colour: tuple = (0.5, 0.5, 0.5)  # linear RGB, the image's average
    opacity: float = 1.0
    failed: str = ""
    bump: str = ""  # the normal map's texture name ('' none)
    winter: Entry | None = None  # the plain texture beside a summer copy the material is drawn in

    @property
    def textured(self) -> bool:
        return self.image is not None


@dataclass
class Materials:
    """A unit's materials, numbered as the posed vertices carry them (`slot`); images read once each, on first use."""

    folder: str
    unit: str
    index: TextureIndex | None
    items: list = field(default_factory=list)
    keys: dict = field(default_factory=dict)
    images: dict = field(default_factory=dict)  # texture path -> (rgba, linear colour) or None
    errors: list = field(default_factory=list)

    def slot(self, shader: str, textures: list) -> int:
        tex = next((t for t in textures[:1] if stem(t) not in BLANK), "")
        bump = next((t for t in textures[1:2] if stem(t) not in BLANK), "")
        key = (shader.lower(), stem(tex), stem(bump))
        k = self.keys.get(key)
        if k is None:
            alpha, kind = SHADERS.get(key[0], ("OPAQUE", None))
            if kind is None and key[1] and key[1] == self.unit.lstrip("_"):
                # the unit's own texture: its camouflage and markings
                kind = "paint"
            self.items.append(Material(shader, tex, alpha, kind, bump=bump))
            k = self.keys[key] = len(self.items) - 1
        return k

    def resolve(self, k: int, side: int = MODEL_IMAGE_SIDE) -> Material:
        """The material with its image read (once); an image that cannot be found or read leaves it colour only."""
        m = self.items[k]
        if m.image is not None or m.failed or not m.texture:
            return m
        e = None
        if self.index is not None:
            if self.folder != "planes":
                # the summer copy beside the texture itself (another unit's copy of that name is another layout)
                base = self.index.find(m.texture, self.folder, self.unit, near_only=True)
                if base is not None:
                    e = self.index.by_path.get(base.name.strip("/")[:-4] + "_su.dds")
                    if e is not None:
                        m.winter = base
            e = e or self.index.find(m.texture, self.folder, self.unit)
        if e is None:
            m.failed = "not found"
            return m
        got = self.images.get(e.name)
        if got is None and e.name not in self.images:
            try:
                rgba = decode_dds(e.read(), side)
                got = (rgba, tuple(float(x) for x in srgb_to_linear(rgba[..., :3].reshape(-1, 3).mean(0) / 255.0)))
            except Exception as err:  # noqa: BLE001 - one bad texture leaves its material colour only
                self.errors.append(f"{e.name}: {err}")
                got = None
            self.images[e.name] = got
        if got is None:
            m.failed = "undecodable"
            return m
        m.entry, m.image, m.colour = e, got[0], got[1]
        if m.alpha == "MASK" and not cut_out(got[0]):
            m.alpha = "OPAQUE"
        if m.alpha == "BLEND":
            m.opacity = float(max(0.25, got[0][..., 3].mean() / 255.0))
        return m


    def winter_image(self, k: int, side: int = MODEL_IMAGE_SIDE) -> np.ndarray | None:
        """The material's winter look (the plain texture beside the summer copy it is drawn in), or None."""
        m = self.resolve(k, side)
        if m.winter is None or m.image is None:
            return None
        key = ("winter", m.winter.name)
        if key not in self.images:
            try:
                self.images[key] = decode_dds(m.winter.read(), side)
            except Exception as err:  # noqa: BLE001 - no winter look then
                self.errors.append(f"{m.winter.name}: {err}")
                self.images[key] = None
        return self.images[key]

    def maps(self, k: int, side: int = MAP_SIDE) -> tuple[np.ndarray | None, np.ndarray | None]:
        """(normal map RGB, metal/roughness RGB) of a textured opaque material, each None when it has none."""
        m = self.resolve(k)
        if m.image is None or m.alpha != "OPAQUE" or m.kind in ("glass", "emissive"):
            return None, None
        normal = None
        e = self.index.find(m.bump, self.folder, self.unit) if (self.index is not None and m.bump) else None
        if e is not None:
            key = ("normal", e.name, side)
            if key not in self.images:
                try:
                    self.images[key] = normal_rgb(decode_dds(e.read(), side))
                except Exception as err:  # noqa: BLE001 - no normal map then
                    self.errors.append(f"{e.name}: {err}")
                    self.images[key] = None
            normal = self.images[key]
        a = m.image[..., 3]
        mr = None
        if int(a.min()) < 255:  # a texture without alpha has no shine map: the factors stand
            from PIL import Image

            if max(a.shape) > side:
                s = side / max(a.shape)
                a = np.asarray(Image.fromarray(np.ascontiguousarray(a)).resize(
                    (max(1, round(a.shape[1] * s)), max(1, round(a.shape[0] * s))), Image.BILINEAR))
            mr = np.stack([np.full(a.shape, 255, np.uint8), (255 - a).astype(np.uint8), np.zeros(a.shape, np.uint8)], -1)
        return normal, mr


def normal_rgb(img: np.ndarray) -> np.ndarray:
    """A `_B` map (RGBA as decoded: x red or, when red is empty, alpha; y green pointing down) as a glTF normal map,
    RGB uint8, +Y up, z rebuilt."""
    r = img[..., 0].astype(np.int16)
    xa = int(r.max()) - int(r.min()) <= 4 and abs(float(r.mean()) - 128) > 32
    x = (img[..., 3] if xa else img[..., 0]).astype(np.float32) / 127.5 - 1
    y = 1 - img[..., 1].astype(np.float32) / 127.5
    q = x * x + y * y
    k = np.where(q > 1, 1 / np.sqrt(np.maximum(q, 1e-12)), 1.0)
    x, y = x * k, y * k
    z = np.sqrt(np.clip(1 - x * x - y * y, 0, 1))
    return np.clip(np.round((np.stack([x, y, z], -1) + 1) * 127.5), 0, 255).astype(np.uint8)


def cut_out(image: np.ndarray) -> bool:
    """Whether an image's alpha cuts shapes out (a share of clear and of solid pixels) rather than holding shine."""
    a = image[..., 3]
    return bool((a < 32).mean() >= 0.03 and (a > 128).mean() >= 0.03)


def sample_colours(image: np.ndarray, uv: np.ndarray, size: int = 32) -> np.ndarray:
    """Linear RGB of an image around each UV (its `size`-pixel average, wrapped as the sampler repeats): a vertex's
    colour for a draw without the image."""
    from PIL import Image

    small = np.asarray(Image.fromarray(np.ascontiguousarray(image[..., :3])).resize((size, size), Image.BOX),
                       np.float64) / 255.0
    lin = srgb_to_linear(small)
    u = np.floor(np.mod(uv[:, 0], 1.0) * size).astype(np.int64).clip(0, size - 1)
    v = np.floor(np.mod(uv[:, 1], 1.0) * size).astype(np.int64).clip(0, size - 1)
    return lin[v, u]


def encode(image: np.ndarray, alpha: str, quality: int = JPEG_QUALITY) -> tuple[bytes, str]:
    """An image as the contract writes it: JPEG (q 85, maps q 90) when opaque, PNG when its alpha is used."""
    from PIL import Image

    out = io.BytesIO()
    if alpha in ("MASK", "BLEND"):
        Image.fromarray(np.ascontiguousarray(image, np.uint8), "RGBA").save(out, format="PNG", optimize=True)
        return out.getvalue(), "image/png"
    Image.fromarray(np.ascontiguousarray(image[..., :3], np.uint8)).save(out, format="JPEG", quality=quality,
                                                                         subsampling=0)
    return out.getvalue(), "image/jpeg"


def halve(image: np.ndarray) -> np.ndarray:
    from PIL import Image

    h, w = image.shape[:2]
    im = Image.fromarray(np.ascontiguousarray(image), "RGBA" if image.shape[2] == 4 else "RGB")
    return np.asarray(resize_bands(im, (max(1, w // 2), max(1, h // 2)), Image.LANCZOS), np.uint8).copy()


def glass_image(image: np.ndarray) -> np.ndarray:
    """A pane's image for BLEND: its alpha kept, but never below a quarter, so clear glass still shows as glass."""
    out = image.copy()
    out[..., 3] = np.maximum(out[..., 3], 64)
    return out


__all__ = ["DdsError", "Material", "Materials", "TextureIndex", "decode_dds", "encode", "glass_image", "halve",
           "index_for", "normal_rgb", "sample_colours", "srgb_to_linear", "stem", "MAP_SIDE", "MODEL_IMAGE_SIDE",
           "UNIT_IMAGE_BUDGET", "UNIT_MAP_BUDGET"]
