"""
Where IL-2 is installed, and which maps it has.

Great Battles: every `height.hini` in the archives is a map (seasons of one map
are separate entries that usually share one heightmap). IL-2 Series (Korea):
the archives have no readable names, so its heightmaps are found by their
header (a `height.dat` layout with sectors of 128 samples), and it ships no
readable `height.hini`, so its maps have no corner coordinates here.
"""

from __future__ import annotations

import os
import struct
from pathlib import Path

import numpy as np

from . import landmarks
from .gtp import Entry, read_table, scan_chain
from .hini import parse_hini
from .level import MapSource

_FOLDERS = ("IL-2 Sturmovik Battle of Stalingrad", "IL-2 Sturmovik Great Battles", "IL2Series")


def steam_libraries() -> list[Path]:
    """Every Steam library (Windows, Linux native, flatpak and Steam Deck, macOS)."""
    from .app import paths

    return paths.steam_libraries()


def _launcher_folders() -> list[Path]:
    """Where the game's own launcher usually installs it (Windows)."""
    if os.name != "nt":
        return []
    bases = [Path(os.environ.get(v, d)) for v, d in (("ProgramFiles", r"C:\Program Files"),
                                                     ("ProgramFiles(x86)", r"C:\Program Files (x86)"))]
    bases += [Path(r"C:\Games"), Path("C:\\")]
    return [b / f for b in bases for f in _FOLDERS]


def find_installs(given: list[str] | None = None) -> list[Path]:
    """Every IL-2 folder found: the ones given (`--game`, `HEAT3D_IL2_GAME`), else Steam's and the launcher's usual folders."""
    out: list[Path] = []
    wanted = list(given or [])
    if os.environ.get("HEAT3D_IL2_GAME"):
        wanted += os.environ["HEAT3D_IL2_GAME"].split(os.pathsep)
    cands = [Path(g) for g in wanted] or (
        [lib / "steamapps" / "common" / f for lib in steam_libraries() for f in _FOLDERS] + _launcher_folders())
    for c in cands:
        if (c / "data").is_dir() and any((c / "data").glob("Maps*.gtp")) and c not in out:
            out.append(c)
    return out


def _game_name(root: Path) -> str:
    return "Korea" if (root / "bin" / "game" / "IL2Series.exe").exists() else "Great Battles"


def maps_great_battles(root: Path) -> list[MapSource]:
    files: dict[str, Entry] = {}
    for archive in sorted((root / "data").glob("*.gtp")):
        if not archive.name.lower().startswith(("maps", "locations")):
            continue
        for e in read_table(archive):
            files.setdefault(e.name, e)
    out: list[MapSource] = []
    fits: dict[str, dict | None] = {}
    for name, e in sorted(files.items()):
        if not name.endswith("/height.hini"):
            continue
        hini = parse_hini(e.read())
        hm = files.get(hini.path("height_map") or "")
        if hm is None:
            continue
        wm = files.get(hini.path("water_map") or "")
        folder = name.split("/")[-2]
        src = MapSource(folder, hini, hm, wm, "Great Battles")
        src.wtr = files.get(hini.path("water") or "")
        # The ground-decal meshes the map draws (textures.tini's surface_meshN); their town faces are kept.
        tini = files.get(name.rsplit("/", 1)[0] + "/textures.tini")
        src.tini, src.files = tini, files
        src.forest = files.get(hini.path("forest_map") or "")
        if tini is not None:
            t = parse_hini(tini.read())
            meshes = [t.path(k) for k in sorted(t.values) if k.startswith("surface_mesh")]
            src.towns = [files[m] for m in meshes if m in files]
        # A landmark fit for map families whose own corners are known to be wrong; used only where
        # the build finds the corners do not span the map.
        family = next((f for f in landmarks.LOCATION_PREFIX if f in folder), None)
        if family:
            if family not in fits:
                found = []
                for path, entry in files.items():
                    base = path.rsplit("/", 1)[-1]
                    if path.endswith(".ldfbin") and base.startswith(landmarks.LOCATION_PREFIX[family]):
                        found += landmarks.parse_ldfbin(entry.read())
                fits[family] = landmarks.fit_named(found, landmarks.WESTERN_FRONT)
            src.affine = fits[family]
            if src.affine:
                src.notes.append(f"a landmark fit is attached: {len(src.affine['landmarks'])} towns and airfields of the "
                                 f"game's location databases against their real positions (rms {src.affine['rmsMetres']} m)")
        src.root = root
        out.append(src)
    # The buildings, bridges and airfield buildings: the editor templates that may hold each map's objects.
    from . import templates

    found = templates.find_templates(root)
    if found:
        by_map = templates.assign(found, [m.name for m in out])
        for m in out:
            m.templates = by_map.get(m.name, [])
    return out


def maps_korea(root: Path) -> list[MapSource]:
    """The Korea map: its heightmap and water map (found by their header), placed by `korea.py`."""
    found: list[tuple[Entry, tuple]] = []
    for archive in sorted((root / "data").glob("Maps*.gtp")):
        with archive.open("rb") as fh:
            for e in scan_chain(archive):
                if e.size < 1 << 20:
                    continue
                fh.seek(e.offset + 32)
                head = fh.read(32)
                w, h, sx, sy, ss = struct.unpack_from("<5I", head, 0)
                (cell,) = struct.unpack_from("<f", head, 20)
                if ss == 128 and 0 < w <= sx * ss and 0 < h <= sy * ss and sx * ss - w < ss and 1 <= cell <= 5000:
                    found.append((e, (w, h, cell)))
    if not found:
        return []
    # The largest file is the terrain; one of the same shape and much smaller is the water map
    # (flat patches compress well). Copies in several archives are the same file.
    found.sort(key=lambda t: -t[0].size)
    height, shape = found[0]
    water = next((e for e, s in found if s == shape and e.size < height.size // 4), None)
    from . import korea
    from .heightdat import read_sampled

    airfields, ship_y = korea.mission_objects(root)
    affine = korea.fit_affine(airfields)
    mode = None
    if water is not None:
        sample, *_ = read_sampled(water.read(), 64)
        vals, counts = np.unique(sample[sample > 0], return_counts=True)
        mode = int(vals[counts.argmax()]) if len(vals) else None
    settings = korea.sea_settings(ship_y, mode)
    notes = []
    if affine:
        notes.append(f"placed by fitting {len(affine['landmarks'])} airfields of the game's missions to the real "
                     f"airfields (rms {affine['rmsMetres']} m)")
    if settings:
        notes.append(f"heightMul {settings['heightMul']} and SeaLevel {settings['SeaLevel']:.4f} estimated: "
                     + settings["from"])
    else:
        notes.append("height scale unknown (no ships on the water in the missions): heights are raw / 256")
    w, h, cell = shape
    return [MapSource("korea", None, height, water, "Korea", affine=affine, heights=settings, notes=notes)]


def all_maps(roots: list[Path]) -> list[MapSource]:
    out: list[MapSource] = []
    for r in roots:
        out += maps_korea(r) if _game_name(r) == "Korea" else maps_great_battles(r)
    return out
