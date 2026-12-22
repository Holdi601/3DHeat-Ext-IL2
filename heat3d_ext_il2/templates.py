"""
The mission editor's templates (`data/Template/*.Group`, loose text files in the install): where the game's
buildings, bridges and airfield buildings stand.

A map's own files hold no buildings: towns, railway stations, airfields and bridges are mission objects, and the
game ships them as editor templates a mission imports. A template is nested text:

    Group
    {
      Name = "...";
      Block
      {
        XPos = 1234.5; YPos = 66.0; ZPos = 6789.0;
        XOri = 0.00; YOri = 94.97; ZOri = 0.00;
        Model = "graphics\\blocks\\some_quarter.mgm";
        ...
        Damaged { 0 = 1; 2 = 1; }
      }
    }

Kept are `Block`, `Bridge` and `Ground` objects with a model; everything else (`MCU_*` triggers and icons,
`Vehicle`, `Flag`, `Airfield`, chart points ...) is not a building. XPos is the game's x (north from the south
edge), ZPos its z (east from the west edge), the frame of the heightmap and the town meshes; YOri the turn about the
vertical in degrees (0 = the model's front to the north, 90 = to the east). YPos is the same for a whole group, not
the ground's height: the level puts each object on its own ground. `Damaged` lists sub-objects a mission starts
destroyed; the level draws every object intact and counts them.

Which templates belong to which map is not written anywhere: the templates are named after the map family, the
map folders after the map and its season, and the two spellings differ. `assign` matches them by name (the same
word, one a prefix of the other, an abbreviation: initial letter + the end of the name, or the initials of a short
folder name), and the level then keeps a template only when at least half its objects lie inside the map's play
area (`inside_share`). A template that names no map by any of these rules goes to the maps whose folder names
no family. A template that names a season (`_su`, `_wi`, ...) goes only to the maps of that season.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

#: Object types that are drawn, and what the level calls them.
KEEP = {"block": "blocks", "bridge": "bridges", "ground": "grounds"}

#: Season words in map folder names and template names, as one spelling each.
SEASONS = {"s": "su", "su": "su", "summer": "su", "w": "wi", "wi": "wi", "winter": "wi", "a": "au", "au": "au",
           "autumn": "au", "sp": "sp", "spring": "sp", "sw": "sw"}
#: Single letters are seasons only at the end of a folder name; in a template name only the longer forms count.
_TEMPLATE_SEASONS = {k: v for k, v in SEASONS.items() if len(k) > 1}
#: Words of a map folder name that name neither the map nor its season.
_FOLDER_WORDS = {"landscape", "early", "late"}

#: Two placements of the same model closer than this (metres) and turned alike (degrees) are one object.
DEDUPE_METRES = 1.0
DEDUPE_DEGREES = 1.0


@dataclass
class Objects:
    """Placed objects: parallel arrays, `model` an index into `models` (paths as the archives file them)."""

    models: list = field(default_factory=list)
    model: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int32))
    kind: np.ndarray = field(default_factory=lambda: np.zeros(0, "<U7"))  # blocks, bridges, grounds
    pos: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))  # XPos, YPos, ZPos
    ori: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))  # XOri, YOri, ZOri (degrees)
    damaged: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int32))  # sub-objects marked destroyed

    def __len__(self) -> int:
        return len(self.model)

    def take(self, keep: np.ndarray) -> "Objects":
        return Objects(self.models, self.model[keep], self.kind[keep], self.pos[keep], self.ori[keep],
                       self.damaged[keep])

    def path(self, i: int) -> str:
        return self.models[int(self.model[i])]


def model_path(text: str) -> str:
    """A model as the archives file it: lower case, forward slashes, no leading slash."""
    return text.strip().strip('"').replace("\\", "/").lower().lstrip("/")


def _number(text: str | None) -> float:
    try:
        return float(text) if text is not None else 0.0
    except ValueError:
        return float("nan")


def parse_group(text: str) -> Objects:
    """Every kept object of a template's text, in file order."""
    stack: list[tuple[str, dict]] = []
    pending = ""
    rows: list[tuple] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        if line.endswith("{") and "=" not in line:
            head = line[:-1].strip()
            stack.append(((head or pending).lower(), {}))
            pending = ""
            continue
        if line == "}" or line.startswith("}"):
            if not stack:
                continue
            kind, fields = stack.pop()
            if kind == "damaged":
                if stack:
                    hit = sum(1 for k, v in fields.items() if k != "__damaged" and _number(v) != 0)
                    stack[-1][1]["__damaged"] = stack[-1][1].get("__damaged", 0) + hit
            elif kind in KEEP and fields.get("model"):
                rows.append((KEEP[kind], model_path(fields["model"]),
                             _number(fields.get("xpos")), _number(fields.get("ypos")), _number(fields.get("zpos")),
                             _number(fields.get("xori")), _number(fields.get("yori")), _number(fields.get("zori")),
                             int(fields.get("__damaged", 0))))
            continue
        if "=" in line:
            if stack:
                key, _, value = line.partition("=")
                value = value.strip()
                if value.endswith(";"):
                    value = value[:-1].strip()
                stack[-1][1][key.strip().lower()] = value.strip('"')
            continue
        pending = line  # a type name; its `{` follows on the next line
    return _objects(rows)


def _objects(rows: list[tuple]) -> Objects:
    models: dict[str, int] = {}
    ids = [models.setdefault(r[1], len(models)) for r in rows]
    out = Objects(list(models), np.asarray(ids, np.int32), np.asarray([r[0] for r in rows], "<U7"),
                  np.asarray([r[2:5] for r in rows], np.float64).reshape(-1, 3),
                  np.asarray([r[5:8] for r in rows], np.float64).reshape(-1, 3),
                  np.asarray([r[8] for r in rows], np.int32))
    good = np.isfinite(out.pos).all(1) & np.isfinite(out.ori).all(1)
    return out if good.all() else out.take(good)


def read_group(path: Path) -> Objects:
    """A template file (the game writes them in the Windows Cyrillic code page)."""
    return parse_group(Path(path).read_bytes().decode("cp1251", "replace"))


def concat(parts: list[Objects]) -> Objects:
    """Several templates' objects as one, their model lists merged."""
    models: dict[str, int] = {}
    ids, kinds, pos, ori, dmg = [], [], [], [], []
    for p in parts:
        remap = np.asarray([models.setdefault(m, len(models)) for m in p.models] or [0], np.int32)
        ids.append(remap[p.model] if len(p) else p.model)
        kinds.append(p.kind)
        pos.append(p.pos)
        ori.append(p.ori)
        dmg.append(p.damaged)
    if not parts:
        return Objects()
    return Objects(list(models), np.concatenate(ids).astype(np.int32), np.concatenate(kinds),
                   np.concatenate(pos), np.concatenate(ori), np.concatenate(dmg))


def dedupe(objs: Objects, metres: float = DEDUPE_METRES, degrees: float = DEDUPE_DEGREES) -> tuple[Objects, int]:
    """Objects without the copies several templates share (one template the whole map, another its towns): the
    same model within `metres` and turned alike within `degrees` is kept once, the first. Returns (kept, dropped)."""
    if not len(objs):
        return objs, 0
    cell = max(metres, 1e-6)
    seen: dict[tuple, list[int]] = {}
    keep = np.ones(len(objs), bool)
    gx = np.floor(objs.pos[:, 0] / cell).astype(np.int64)
    gz = np.floor(objs.pos[:, 2] / cell).astype(np.int64)
    yaw = np.mod(objs.ori[:, 1], 360.0)
    x, z, m = objs.pos[:, 0], objs.pos[:, 2], objs.model
    for i in range(len(objs)):
        mi, cx, cz = int(m[i]), int(gx[i]), int(gz[i])
        dup = False
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                for j in seen.get((mi, cx + dx, cz + dz), ()):
                    turn = abs(yaw[i] - yaw[j]) % 360.0
                    if (x[i] - x[j]) ** 2 + (z[i] - z[j]) ** 2 <= metres * metres and min(turn, 360 - turn) <= degrees:
                        dup = True
                        break
                if dup:
                    break
            if dup:
                break
        if dup:
            keep[i] = False
        else:
            seen.setdefault((mi, cx, cz), []).append(i)
    return objs.take(keep), int((~keep).sum())


def inside(objs: Objects, limits: tuple[float, float, float, float]) -> np.ndarray:
    """Which objects lie inside (min x, min z, max x, max z)."""
    x0, z0, x1, z1 = limits
    x, z = objs.pos[:, 0], objs.pos[:, 2]
    return (x >= x0) & (x <= x1) & (z >= z0) & (z <= z1)


def inside_share(objs: Objects, limits: tuple[float, float, float, float]) -> float:
    return float(inside(objs, limits).mean()) if len(objs) else 0.0


# --- which templates go with which map ---------------------------------------------------------------------------


def folder_words(name: str) -> tuple[list[str], str | None]:
    """A map folder name as (the words naming the map, its season or None)."""
    words = [w for w in re.split(r"[_\-\s]+", name.lower()) if w]
    family, season = [], None
    for w in words:
        if w in _FOLDER_WORDS:
            continue
        if w in SEASONS and (family or w != words[0]):
            season = season or SEASONS[w]
            continue
        if season is None:
            family.append(w)
    return family, season


def template_words(stem: str) -> tuple[str, str | None]:
    """A template file's stem as (the word naming its map family, its season or None)."""
    words = [w for w in re.split(r"[_\-\s]+", stem.lower()) if w]
    season = next((_TEMPLATE_SEASONS[w] for w in words[1:] if w in _TEMPLATE_SEASONS), None)
    return (words[0] if words else ""), season


def _subsequence(short: str, long: str) -> bool:
    it = iter(long)
    return all(c in it for c in short)


def names_match(family: str, words: list[str]) -> bool:
    """Whether a template family word names the map whose folder has `words`: the same word, one a prefix of the
    other (4 letters at least), an abbreviation (its first letter and the end of the name), or a folder name of
    two or three letters that are the template word's initials (in order, the first one first)."""
    if not family or not words:
        return False
    joined = "".join(words)
    for m in [*words, joined]:
        if family == m:
            return True
        if min(len(family), len(m)) >= 4 and (family.startswith(m) or m.startswith(family)):
            return True
    if len(family) >= 4 and family[0] == joined[0] and len(joined) > len(family) and joined.endswith(family[1:]):
        return True
    return 2 <= len(joined) <= 3 and joined[0] == family[0] and _subsequence(joined, family)


def find_templates(root: Path) -> list[Path]:
    folder = Path(root) / "data" / "Template"
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".group")


def assign(templates: list[Path], maps: list[str]) -> dict[str, list[Path]]:
    """For each map folder name, the templates that may hold its objects (by name and season; the level then
    checks each against the map's play area)."""
    fam_of = {m: folder_words(m) for m in maps}
    named: dict[Path, list[str]] = {}
    for t in templates:
        fam, _ = template_words(t.stem)
        named[t] = [m for m in maps if names_match(fam, fam_of[m][0])]
    out: dict[str, list[Path]] = {m: [] for m in maps}
    for m in maps:
        words, season = fam_of[m]
        cands = [t for t in templates if (m in named[t]) or (not named[t] and not words)]
        seasons = {template_words(t.stem)[1] for t in cands} - {None}
        want = season or "su"
        if want not in seasons:
            want = "su"  # a season without its own templates takes the summer ones
        out[m] = [t for t in cands if template_words(t.stem)[1] in (None, want)]
    return out


__all__ = ["KEEP", "Objects", "assign", "concat", "dedupe", "find_templates", "folder_words", "inside",
           "inside_share", "model_path", "names_match", "parse_group", "read_group", "template_words"]
