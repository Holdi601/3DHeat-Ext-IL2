"""
Where things are: the IL-2 theatres (the viewer's src/world/theatres.ts, `il2-*`), the geo origin, and the
mission report's game metres as latitude/longitude.

Game metres (mission files, report `POS(x,y,z)`): x north from the map's south edge, y the game's height, z east
from its west edge (the convention of this tool's level extractor, `level.py`). They become latitude/longitude by,
in this order:

1. `fit`: a least-squares affine fit of report places against the game's own ACMI track of the same object at the
   same moment (the report id and the ACMI hex id are the game's one object id). Exact for the mission at hand.
2. `LevelFrame`: the map's corners (height.hini's MapNW/NE/SE/SW, written into the extracted level's JSON by
   `heat3d-il2-level extract`), each place by bilinear interpolation, as the level itself is built. The map is
   found by the mission's own file (`HMap`/`GuiMap`, the level's `seasons` list).
3. neither: the game's metres are kept (X east = z, Y north = x, about the map's south-west corner) and the file
   says so (`frame: game-metres`, no geo).

Altitude: the ACMI's altitude where the object has a track; else y minus the map's sea level (SeaLevel x
heightMul of height.hini, from the level JSON), else y as it is.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path

from ..simtable import tangent_plane

#: The viewer's IL-2 theatres: id, name, box (south, north, west, east), origin (lat, lon).
THEATRES = [
    ("il2-stalingrad", "Stalingrad", (47.5, 50.0, 42.0, 46.5), (49, 44)),
    ("il2-moscow", "Moscow", (54.3, 57.0, 33.3, 38.3), (56, 37)),
    ("il2-kuban", "Kuban", (43.9, 46.9, 35.5, 40.3), (45, 38)),
    ("il2-rheinland", "Rheinland", (49.5, 53.0, 3.0, 9.5), (51, 6)),
    ("il2-normandy", "Normandy", (48.0, 51.5, -2.5, 2.6), (49, 0)),
    ("il2-prokhorovka", "Prokhorovka", (50.4, 51.4, 35.8, 37.6), (51, 37)),
    ("il2-velikie-luki", "Velikie Luki", (55.8, 56.9, 29.6, 31.5), (56, 31)),
    ("il2-arras", "Arras", (49.6, 50.9, 1.8, 3.9), (50, 3)),
    ("il2-odessa", "Odessa", (45.3, 47.6, 29.5, 33.6), (46, 31)),
    ("il2-leningrad", "Finnish Gulf / Leningrad", (59.2, 61.2, 26.7, 31.3), (60, 30)),
    ("il2-korea", "Korea", (34.5, 41.0, 124.0, 130.0), (40, 125)),
]
#: Map folder words -> theatre, for a map named but not placed (no level JSON, no ACMI).
WORDS = [("stalin", "il2-stalingrad"), ("moscow", "il2-moscow"), ("kuban", "il2-kuban"),
         ("rheinland", "il2-rheinland"), ("normandy", "il2-normandy"), ("prokhorovka", "il2-prokhorovka"),
         ("velikie", "il2-velikie-luki"), ("luki", "il2-velikie-luki"), ("arras", "il2-arras"),
         ("odessa", "il2-odessa"), ("leningrad", "il2-leningrad"), ("korea", "il2-korea")]


@dataclass
class Theatre:
    id: str
    name: str
    box: tuple[float, float, float, float]
    origin: tuple[float, float]


def theatres() -> list[Theatre]:
    return [Theatre(*t) for t in THEATRES]


def theatre_at(lat: float, lon: float) -> Theatre | None:
    """The theatre whose box holds the point; of several, the one whose centre is nearest."""
    hits = [t for t in theatres() if t.box[0] <= lat <= t.box[1] and t.box[2] <= lon <= t.box[3]]
    if not hits:
        return None
    return min(hits, key=lambda t: (lat - (t.box[0] + t.box[1]) / 2) ** 2 + (lon - (t.box[2] + t.box[3]) / 2) ** 2)


def theatre_by_map(name: str) -> Theatre | None:
    n = (name or "").lower()
    for w, tid in WORDS:
        if w in n:
            return next(t for t in theatres() if t.id == tid)
    return None


def geo_origin(theatre: Theatre | None, first: tuple[float, float] | None) -> dict | None:
    """The contract's origin: the theatre's, else the first fix rounded to whole degrees."""
    if theatre is not None:
        return {"lat0": float(theatre.origin[0]), "lon0": float(theatre.origin[1])}
    if first is not None:
        return {"lat0": float(round(first[0])), "lon0": float(round(first[1]))}
    return None


# ------------------------------------------------------------------ level JSON


@dataclass
class LevelFrame:
    """A map's place on the earth, from its extracted level's JSON."""
    map: str
    corners: dict[str, tuple[float, float]]
    width_m: float  # east-west: (samples - 1) * cell
    height_m: float  # north-south
    sea: float | None  # metres of the game's height at sea level
    seasons: list[str]

    def latlon(self, x: float, z: float) -> tuple[float, float]:
        u = z / self.width_m
        v = (self.height_m - x) / self.height_m
        nw, ne, se, sw = (self.corners[k] for k in ("MapNW", "MapNE", "MapSE", "MapSW"))
        top = (nw[0] + (ne[0] - nw[0]) * u, nw[1] + (ne[1] - nw[1]) * u)
        bot = (sw[0] + (se[0] - sw[0]) * u, sw[1] + (se[1] - sw[1]) * u)
        return top[0] + (bot[0] - top[0]) * v, top[1] + (bot[1] - top[1]) * v

    def centre(self) -> tuple[float, float]:
        return self.latlon(self.height_m / 2, self.width_m / 2)


def level_frame(doc: dict) -> LevelFrame | None:
    try:
        c = {k: (float(v["lat"]), float(v["lon"])) for k, v in doc["corners"].items()}
        w, h = doc["heightmap"]["samples"]
        cell = float(doc["heightmap"]["cell"])
        mul = doc["heightmap"].get("heightMul")
        sea = doc["heightmap"].get("seaLevel")
    except (KeyError, TypeError, ValueError):
        return None
    if not all(k in c for k in ("MapNW", "MapNE", "MapSE", "MapSW")):
        return None
    return LevelFrame(doc.get("map", ""), c, (w - 1) * cell, (h - 1) * cell,
                      float(sea) * float(mul) if sea is not None and mul is not None else None,
                      [s.lower() for s in doc.get("seasons", [])])


def level_dirs(extra: list[str] | None = None) -> list[Path]:
    from ..app import paths

    out = [Path(p) for p in extra or []]
    if os.environ.get("HEAT3D_LEVELS"):
        out.append(Path(os.environ["HEAT3D_LEVELS"]))
    out.append(paths.levels_dir())
    return [p for p in dict.fromkeys(out) if p.is_dir()]


def level_frames(dirs: list[Path]) -> list[LevelFrame]:
    out = []
    for d in dirs:
        for sub in ("il2", "il2-korea"):
            for p in sorted((d / sub).glob("*/*.json")) if (d / sub).is_dir() else []:
                try:
                    doc = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if doc.get("format") == "heat3d-il2-level":
                    f = level_frame(doc)
                    if f:
                        out.append(f)
    return out


def frame_for_map(frames: list[LevelFrame], map_folder: str) -> LevelFrame | None:
    m = (map_folder or "").lower()
    if not m:
        return None
    return next((f for f in frames if f.map.lower() == m or m in f.seasons), None)


_LANDSCAPE = re.compile(rb"landscape_[A-Za-z0-9_]+", re.I)


def mission_map(game_dirs: list[Path], mfile: str) -> str | None:
    """The map folder (`landscape_stalin_w`) a mission names, from its file when it is on this machine (the report's
    MFile is relative to `<game>/data`; the text `.Mission` beside a `.msnbin` is tried first)."""
    if not mfile:
        return None
    rel = mfile.replace("\\", "/").lstrip("/")
    for g in game_dirs:
        base = Path(g) / "data" / rel
        for p in (base.with_suffix(".Mission"), base, base.with_suffix(".msnbin")):
            try:
                data = p.read_bytes()
            except OSError:
                continue
            m = re.search(rb'GuiMap\s*=\s*"([^"]+)"', data) or re.search(rb'HMap\s*=\s*"[^"]*?(landscape_[^/\\"]+)', data, re.I)
            if m:
                return m.group(1).decode("latin-1")
            m = _LANDSCAPE.search(data)
            if m:
                return m.group(0).decode("latin-1")
    return None


# ------------------------------------------------------------------ fit from the ACMI


@dataclass
class Fit:
    """east/north (metres about origin) = A @ (x, z, 1); altitude = y + dy. rms in metres."""
    a: tuple[float, float, float, float, float, float]
    dy: float
    rms: float
    pairs: int
    origin: tuple[float, float]

    def east_north(self, x: float, z: float) -> tuple[float, float]:
        a = self.a
        return a[0] * x + a[1] * z + a[2], a[3] * x + a[4] * z + a[5]


def _solve3(m: list[list[float]], b: list[float]) -> list[float] | None:
    """3x3 linear system (Cramer); None when singular."""
    def det(q):
        return (q[0][0] * (q[1][1] * q[2][2] - q[1][2] * q[2][1]) - q[0][1] * (q[1][0] * q[2][2] - q[1][2] * q[2][0])
                + q[0][2] * (q[1][0] * q[2][1] - q[1][1] * q[2][0]))
    d = det(m)
    if abs(d) < 1e-9:
        return None
    out = []
    for c in range(3):
        q = [row[:] for row in m]
        for r in range(3):
            q[r][c] = b[r]
        out.append(det(q) / d)
    return out


def fit(pairs: list[tuple[float, float, float, float, float, float]], origin: tuple[float, float]) -> Fit | None:
    """pairs: (x, y, z, lat, lon, alt). Needs 4 or more places that span an area."""
    if len(pairs) < 4:
        return None
    proj = tangent_plane(*origin)
    rows = []
    for x, y, z, lat, lon, alt in pairs:
        e, n = proj(lat, lon)
        rows.append((x / 1000.0, z / 1000.0, e, n, alt - y))
    m = [[0.0] * 3 for _ in range(3)]
    be, bn = [0.0] * 3, [0.0] * 3
    for x, z, e, n, _d in rows:
        v = (x, z, 1.0)
        for i in range(3):
            for j in range(3):
                m[i][j] += v[i] * v[j]
            be[i] += v[i] * e
            bn[i] += v[i] * n
    ce, cn = _solve3(m, be), _solve3(m, bn)
    if ce is None or cn is None:
        return None
    a = (ce[0] / 1000.0, ce[1] / 1000.0, ce[2], cn[0] / 1000.0, cn[1] / 1000.0, cn[2])
    dys = sorted(r[4] for r in rows)
    dy = dys[len(dys) // 2]
    err = [((a[0] * x * 1000 + a[1] * z * 1000 + a[2] - e) ** 2 + (a[3] * x * 1000 + a[4] * z * 1000 + a[5] - n) ** 2)
           for x, z, e, n, _d in rows]
    return Fit(a, dy, math.sqrt(sum(err) / len(err)), len(rows), origin)
