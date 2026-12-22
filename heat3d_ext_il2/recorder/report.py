"""
IL-2 mission reports: the text logs the game (and its dedicated server) writes with `mission_text_log = 1` in
`[KEY = system]` of `data/startup.cfg`: `missionReport(<YYYY-MM-DD_HH-MM-SS>)[<n>].txt` in `text_log_folder`
(default `data/logs/txt`), one mission in numbered pieces. Each line is `T:<tick> AType:<n> <fields>`, ticks at
50 a second from the mission's start (the stamp in the file name, local time).

The fields, as the game's own format strings write them (IL2Series.exe; `inventory.REPORT_FORMATS`):

    KEY:value                 a value up to the next key (TYPE:Bf 109 E-7, NAME:a player's name)
    KEY(...)                  a group: POS(x,y,z), IDS(...), BC(...), BP((x,y,z),...), TARGETS(...), RAD(r)
    (x,y,z)                   a bare place (AType 4 and 10): read as POS

Nothing is dropped: `parse_line` returns every field by its key, so a field or an AType a game update adds is read
(and recorded) without a code change. `ATYPES` names the known types (the game's own enum names); an unknown
number is `atype_<n>`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator

TICKS = 50.0

#: AType numbers as the game's log enum names them (MissionStart, Hit, Damage, Kill, PlayerMissionEnd, TakeOff,
#: Landing, MissionEnd, MissionObjective, AirfieldInfo, PlayerPlane, GroupInit, ObjectSpawned, InfluenceAreaHeader,
#: InfluenceAreaBoundary, LogVersion, BotUninit, PosChanged, BotEjectLeave, RoundEnd, Join, Leave).
ATYPES = {
    0: "mission_start", 1: "hit", 2: "damage", 3: "kill", 4: "sortie_end", 5: "takeoff", 6: "landing",
    7: "mission_end", 8: "objective", 9: "airfield", 10: "player_plane", 11: "group", 12: "object_spawn",
    13: "influence_area", 14: "influence_boundary", 15: "log_version", 16: "bot_deinit", 17: "pos_changed",
    18: "bot_eject", 19: "round_end", 20: "player_join", 21: "player_leave",
}

REPORT_NAME = re.compile(r"^missionReport\((?P<stamp>[^)]+)\)\[(?P<n>\d+)\]\.txt$", re.I)
_HEAD = re.compile(r"^\s*T:(-?\d+)\s+AType:(\d+)\s?(.*)$")
_KEY = re.compile(r"(?:(?<=\s)|^)([A-Za-z][A-Za-z0-9_]*):")
_GROUP = re.compile(r"(?:(?<=\s)|^)([A-Z][A-Z0-9_]*)?\(")


def atype_name(a: int) -> str:
    return ATYPES.get(a, f"atype_{a}")


@dataclass
class Line:
    tick: int
    atype: int
    fields: dict[str, str] = field(default_factory=dict)
    raw: str = ""
    file: str = ""
    n: int = 0  # the line's number in the mission (all pieces in order)

    @property
    def t(self) -> float:
        """Seconds from the mission's start."""
        return self.tick / TICKS

    @property
    def name(self) -> str:
        return atype_name(self.atype)

    def get(self, key: str, default: str = "") -> str:
        return self.fields.get(key, default)

    def int(self, key: str, default: int | None = None) -> int | None:
        v = self.fields.get(key)
        try:
            return int(float(v)) if v not in (None, "") else default
        except ValueError:
            return default

    def num(self, key: str, default: float | None = None) -> float | None:
        v = self.fields.get(key)
        try:
            return float(v) if v not in (None, "") else default
        except ValueError:
            return default

    @property
    def pos(self) -> tuple[float, float, float] | None:
        return triple(self.fields.get("POS"))


def _close(s: str, i: int) -> int:
    """Index of the parenthesis closing the one at `i` (nested groups allowed); len(s) when it is not closed."""
    depth = 0
    for j in range(i, len(s)):
        if s[j] == "(":
            depth += 1
        elif s[j] == ")":
            depth -= 1
            if depth == 0:
                return j
    return len(s)


def parse_fields(body: str) -> dict[str, str]:
    """Every field of a line's body, by key, in the order written. A bare `(x,y,z)` is `POS`; a repeated key gets
    `KEY#2`, `KEY#3` (nothing is overwritten)."""
    out: dict[str, str] = {}

    def put(k: str, v: str) -> None:
        if k in out:
            n = 2
            while f"{k}#{n}" in out:
                n += 1
            k = f"{k}#{n}"
        out[k] = v

    # Groups first (their insides may hold anything), each replaced by blanks so the keys around them stay apart.
    chars = list(body)
    groups: list[tuple[int, str, str]] = []
    i = 0
    while True:
        m = _GROUP.search(body, i)
        if not m:
            break
        start = m.start()
        open_at = m.end() - 1
        # `KEY:(..)` is a value, not a group: leave it to the key pass.
        if m.group(1) is None and start > 0 and body[start - 1] == ":":
            i = m.end()
            continue
        end = _close(body, open_at)
        key = m.group(1) or "POS"
        if m.group(1) is None and triple(body[open_at + 1:end]) is None:
            i = m.end()  # a bare group that is no place (a name's "(DE)") stays part of its value
            continue
        groups.append((start, key, body[open_at + 1:end]))
        for j in range(start, min(end + 1, len(body))):
            chars[j] = " "
        i = end + 1
    rest = "".join(chars)
    keys = list(_KEY.finditer(rest))
    items: list[tuple[int, str, str]] = list(groups)
    for k, m in enumerate(keys):
        end = keys[k + 1].start() if k + 1 < len(keys) else len(rest)
        items.append((m.start(), m.group(1), rest[m.end():end].strip()))
    for _at, k, v in sorted(items, key=lambda x: x[0]):
        put(k.upper(), v.strip())
    return out


def parse_line(text: str, file: str = "", n: int = 0) -> Line | None:
    """One report line; None for a line that is no report line (kept by the caller in the raw table)."""
    m = _HEAD.match(text)
    if not m:
        return None
    return Line(int(m.group(1)), int(m.group(2)), parse_fields(m.group(3)), text.rstrip("\r\n"), file, n)


def triple(s: str | None) -> tuple[float, float, float] | None:
    if not s:
        return None
    try:
        v = [float(x) for x in s.replace(" ", "").split(",")]
    except ValueError:
        return None
    return (v[0], v[1], v[2]) if len(v) == 3 else None


def tuples(s: str | None) -> list[tuple[float, ...]]:
    """`(1,2,3),(4,5,6)` or `1,2,3` as number tuples."""
    if not s:
        return []
    inner = re.findall(r"\(([^()]*)\)", s)
    out = []
    for part in inner or [s]:
        try:
            out.append(tuple(float(x) for x in part.replace(" ", "").split(",") if x != ""))
        except ValueError:
            continue
    return out


def ids(s: str | None) -> list[str]:
    """An id list (`IDS:1,2,3`, `IDS(1,2)`) as strings."""
    return [x.strip() for x in re.split(r"[,\s]+", s or "") if x.strip() not in ("",)]


def stamp_time(stamp: str) -> float | None:
    """The report file's stamp (`2026-12-22_20-15-03`, local time of the machine that wrote it) as unix seconds."""
    try:
        return datetime.strptime(stamp, "%Y-%m-%d_%H-%M-%S").timestamp()
    except ValueError:
        return None


@dataclass
class Mission:
    stamp: str
    pieces: list[Path]

    @property
    def started(self) -> float | None:
        return stamp_time(self.stamp)

    def lines(self) -> Iterator[tuple[str, str]]:
        """(file name, line) of every piece in order, every line whole."""
        for p in self.pieces:
            with p.open("r", encoding="utf-8", errors="replace", newline=None) as f:
                for line in f:
                    yield p.name, line.rstrip("\n")

    def parsed(self) -> Iterator[tuple[str, str, Line | None]]:
        for n, (f, text) in enumerate(self.lines()):
            yield f, text, parse_line(text, f, n)

    def last_write(self) -> float:
        return max((p.stat().st_mtime for p in self.pieces if p.exists()), default=0.0)


def missions(files: Iterable[Path]) -> list[Mission]:
    """Report pieces grouped into missions by their stamp, pieces in number order."""
    groups: dict[str, list[tuple[int, Path]]] = {}
    for p in files:
        m = REPORT_NAME.match(Path(p).name)
        if m:
            groups.setdefault(m.group("stamp"), []).append((int(m.group("n")), Path(p)))
    return [Mission(s, [p for _n, p in sorted(g)]) for s, g in sorted(groups.items())]


def find_missions(folders: Iterable[Path]) -> list[Mission]:
    files: list[Path] = []
    for d in folders:
        d = Path(d)
        if d.is_file():
            files.append(d)
        elif d.is_dir():
            files += [p for p in d.rglob("missionReport(*)*.txt")]
    return missions(dict.fromkeys(p.resolve() for p in files))
