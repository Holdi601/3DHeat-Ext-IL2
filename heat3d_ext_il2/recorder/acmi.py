"""
The game's own Tacview recording (`tacviewrecord = 1` in `[KEY = track_record]`; `data/Tracks/*.acmi`, ACMI 2.1
text, plain or zipped). What IL-2 writes, by its own format strings (IL2Series.exe):

    FileType=text/acmi/tacview, FileVersion=2.1
    0,ReferenceTime=<mission date>Z   0,RecordingTime=<when>Z   0,DataRecorder=IL-2 Sturmovik
    0,DataSource=IL-2 Sturmovik       0,Author=<player>         #<seconds>
    <hex id>,T=<lon>|<lat>|<alt>|<roll>|<pitch>|<yaw>,AGL=<m>,Name=..,Type=..,Coalition=..,Color=..   (a unit appears)
    <hex id>,T=..  /  ,AGL=..         (it moves; empty T fields are unchanged)
    <hex id>,T=..,Type=Projectile+Shell,Name=..   (shells, bombs, rockets, shrapnel, parachutists)
    -<hex id>                          (it leaves the world)

Types it writes: Air+FixedWing, Ground+Vehicle, Ground+Vehicle+Tank, Sea+Watercraft, Air+Light,
Ground+Static+Building+Aerodrome, Medium+Weapon+Bomb, Medium+Weapon+Rocket, Misc+Shrapnel, Air+Parachutist,
Projectile+Shell. Longitude/latitude are absolute (no ReferenceLongitude/Latitude is written); when a file has a
reference, it is added. Files are only ever opened for reading and closed when read: the game's recordings are
never moved, renamed, deleted or held open, so Tacview and the game keep using them. The reader is generic: every property of every object and every global is kept, in the
order written (a property a later game adds is a column without a code change).
"""

from __future__ import annotations

import io
import math
from contextlib import closing
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

#: T components by count, as slots of lon, lat, alt, roll, pitch, yaw, u, v, heading.
T_SLOTS = {3: (0, 1, 2), 5: (0, 1, 2, 6, 7), 6: (0, 1, 2, 3, 4, 5), 9: (0, 1, 2, 3, 4, 5, 6, 7, 8)}


def text_lines(raw) -> Iterator[str]:
    """Logical lines of an ACMI text stream: BOM gone, `\\`-continued lines joined."""
    text = io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace", newline=None)
    pending = ""
    for line in text:
        line = line.rstrip("\n")
        if line.endswith("\\") and not line.endswith("\\\\"):
            pending += line[:-1] + "\n"
            continue
        yield pending + line
        pending = ""
    if pending:
        yield pending


def open_lines(path: Path) -> Iterator[str]:
    with Path(path).open("rb") as f:
        head = f.read(4)
        f.seek(0)
        if head == b"PK\x03\x04":
            with zipfile.ZipFile(f) as z:
                names = [n for n in z.namelist() if not n.endswith("/")]
                if names:
                    with z.open(names[0]) as member:
                        yield from text_lines(member)
        else:
            yield from text_lines(f)


def split_fields(line: str) -> list[str]:
    """Split on commas not escaped with a backslash; `\\,` and `\\\\` unescaped."""
    out, cur, i = [], [], 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur.append(line[i + 1])
            i += 2
            continue
        if c == ",":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


def _f(v: str, default=None):
    try:
        x = float(v)
    except ValueError:
        return default
    return x if math.isfinite(x) else default


@dataclass
class Obj:
    id: str
    props: dict[str, str] = field(default_factory=dict)
    t: list = field(default_factory=lambda: [None] * 9)
    first: float | None = None
    last: float | None = None


@dataclass
class Record:
    """One thing the recording says, at its time `t` (seconds from RecordingTime):
    kind `pos` (an object moved or changed: `obj` its state after the line, `changed` the properties the line set),
    `remove`, `global`, `event` (object 0's Event=...), `time`, `header`, `comment`."""
    kind: str
    t: float
    obj: Obj | None = None
    changed: dict[str, str] = field(default_factory=dict)
    line: str = ""
    new: bool = False


def records(lines, ref: tuple[float, float] = (0.0, 0.0)) -> Iterator[Record]:
    """Every logical line as a Record, objects' state kept (absolute lat/lon, plus a reference where written)."""
    objects: dict[str, Obj] = {}
    now = 0.0
    ref_lon, ref_lat = ref[1], ref[0]
    for line in lines:
        if not line:
            continue
        if line.startswith("//"):
            yield Record("comment", now, line=line)
            continue
        if line[0] == "#":
            now = _f(line[1:].strip(), now)
            yield Record("time", now, line=line)
            continue
        if line[0] == "-":
            o = objects.pop(line[1:].strip().lower(), None)
            yield Record("remove", now, obj=o, line=line)
            continue
        if line.startswith(("FileType=", "FileVersion=")):
            k, _, v = line.partition("=")
            yield Record("header", now, changed={k: v.strip()}, line=line)
            continue
        parts = split_fields(line)
        oid = parts[0].strip().lower()
        props: dict[str, str] = {}
        for p in parts[1:]:
            k, sep, v = p.partition("=")
            if sep:
                props[k.strip()] = v
        if oid == "0":
            ev = {k: v for k, v in props.items() if k == "Event"}
            glob = {k: v for k, v in props.items() if k != "Event"}
            if glob:
                for k, v in glob.items():
                    if k == "ReferenceLongitude":
                        ref_lon = _f(v, 0.0)
                    elif k == "ReferenceLatitude":
                        ref_lat = _f(v, 0.0)
                yield Record("global", now, changed=glob, line=line)
            if ev:
                yield Record("event", now, changed=ev, line=line)
            continue
        o = objects.get(oid)
        new = o is None
        if o is None:
            o = objects[oid] = Obj(oid)
        for k, v in props.items():
            if k == "T":
                comps = v.split("|")
                slots = T_SLOTS.get(len(comps))
                if slots is None:
                    continue
                for slot, c in zip(slots, comps):
                    if c.strip():
                        x = _f(c, None)
                        if x is not None:
                            if slot == 0:
                                x += ref_lon
                            elif slot == 1:
                                x += ref_lat
                            o.t[slot] = x
            else:
                o.props[k] = v
        if o.first is None:
            o.first = now
        o.last = now
        yield Record("pos", now, obj=o, changed=props, line=line, new=new)


def recording_time(globs: dict[str, str]) -> float | None:
    """RecordingTime as unix seconds (the file says Z)."""
    v = globs.get("RecordingTime")
    if not v:
        return None
    try:
        d = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def head_globals(path: Path, limit: int = 400) -> dict[str, str]:
    """The globals at the start of a recording (its first `limit` lines), without reading it all."""
    out: dict[str, str] = {}
    with closing(open_lines(path)) as lines:  # the file closed at once, also when stopping early
        for i, line in enumerate(lines):
            if i >= limit:
                break
            if line.startswith("0,"):
                for p in split_fields(line)[1:]:
                    k, sep, v = p.partition("=")
                    if sep and k != "Event":
                        out[k] = v
    return out


def last_time(path: Path, tail: int = 1 << 20) -> float | None:
    """The last `#t` of a plain-text recording (read from its end), None for a zipped one or none found."""
    try:
        with Path(path).open("rb") as f:
            if f.read(4) == b"PK\x03\x04":
                return None
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - tail))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    for line in reversed(text.splitlines()):
        if line.startswith("#"):
            return _f(line[1:].strip(), None)
    return None
