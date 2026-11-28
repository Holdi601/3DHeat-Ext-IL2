"""
The weapons, ammunition and equipment of the user's own Great Battles install, for `catalog.json`.

Read from the plain-text object files in the script archives (`Scripts*.gtp`):

- `luascripts/worldobjects/weapons/<gun>.txt`: the guns and cannons the planes, vehicles and ships carry
  (`Name`, calibre `Gage` in mm, `Mass` in kg) -> kind `weapon`.
- `luascripts/worldobjects/ballistics/**.txt`: what they fire and drop (`object_name`, which the game's own
  mission logs name a hit by, and `Mass`): bullets and shells, bombs, rockets, containers -> kind `ammo`;
  flares and smoke (signal flares, smoke generators and smoke grenades) -> kind `gadget`.

Only those few keys are read; the rest of each file (ballistics, armour penetration tables, animations) is left.
"""

from __future__ import annotations

import re
from pathlib import Path

from .gtp import read_table

_ROOT = "/luascripts/worldobjects/"
_KEY = re.compile(rb'^\s*(name|object_name|gage|mass)\s*=\s*("[^"]*"|[-+0-9.eE]+)', re.M | re.I)


def _keys(data: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _KEY.finditer(data):
        out.setdefault(m.group(1).decode().lower(), m.group(2).decode("latin1").strip().strip('"').strip())
    return out


def _num(v: str | None) -> float | None:
    try:
        return round(float(v), 3) if v not in (None, "") else None
    except ValueError:
        return None


def _class(path: str, oid: str) -> tuple[str, str]:
    """(kind, class) of a ballistics file from its folder, file name and object name."""
    low = (path + "/" + oid).lower()
    base = path.lower().rsplit("/", 1)[-1].removesuffix(".txt")
    if "flare" in low or "smoke" in low or "smk" in base.split("_"):
        return "gadget", "smoke" if ("smoke" in low or "smk" in low) else "flare"
    # The file name first: the bombs folder holds the rockets too.
    for prefix, kind, cls in (("parachute_", "gadget", "parachute"), ("rkt_", "ammo", "rocket"),
                              ("rocket_", "ammo", "rocket"), ("cluster_", "ammo", "cluster"),
                              ("grenade_", "ammo", "grenade"), ("container_", "ammo", "container"),
                              ("bomb_", "ammo", "bomb")):
        if base.removeprefix("npc_").startswith(prefix):
            return kind, cls
    for word in ("torpedo", "bullet", "shell", "mine"):
        if word in base:
            return "ammo", word
    if "/containers/" in low:
        return "ammo", "container"
    if "/bombs/" in low:
        return "ammo", "bomb"
    return "ammo", "projectile"


def read(root: Path) -> list[dict]:
    """Every gun, ammunition type and flare/smoke item of the install, as catalogue items (unsorted)."""
    files: dict[str, object] = {}
    for archive in sorted((root / "data").glob("Scripts*.gtp")):
        for e in read_table(archive):
            if e.name.startswith(_ROOT) and e.name.endswith(".txt"):
                files.setdefault(e.name, e)
    items: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for name, e in sorted(files.items()):
        rel = name[len(_ROOT):]
        top = rel.split("/", 1)[0]
        if top not in ("weapons", "ballistics"):
            continue
        k = _keys(e.read())
        stem = rel.rsplit("/", 1)[-1][:-4]
        if top == "weapons":
            uid = k.get("name") or stem.lstrip("_")
            kind, cls = "weapon", "gun"
        else:
            uid = k.get("object_name") or ""
            if not uid:
                continue
            kind, cls = _class(rel, uid)
        if (kind, uid.lower()) in seen:
            continue
        seen.add((kind, uid.lower()))
        nums = {}
        for key, out in (("gage", "calibreMm"), ("mass", "massKg")):
            v = _num(k.get(key))
            if v is not None and v > 0.001:
                nums[out] = v
        items.append({"id": uid, "kind": kind, "name": uid, "key": uid, "class": cls, "nation": _nation(stem),
                      "file": stem, "numbers": nums})
    return items


#: The country word in a ballistics file name (`bomb_ger_sc250`, `bullet_rus_12-7`).
_NATIONS = {"ger": "de", "rus": "su", "usa": "us", "gbr": "gb", "eng": "gb", "fra": "fr", "ita": "it", "jpn": "jp",
            "hun": "hu", "rom": "ro", "fin": "fi"}


def _nation(stem: str) -> str:
    for part in stem.lower().split("_"):
        if part in _NATIONS:
            return _NATIONS[part]
    return ""
