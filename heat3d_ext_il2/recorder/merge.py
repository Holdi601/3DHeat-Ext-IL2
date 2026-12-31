"""
One mission into one `.3dheat` (`recorder convert`): the mission report, the game's ACMI and the recorder's UDP
captures merged on one clock.

The clock: the report's (its file's stamp + T/50). The ACMI is put on it by the units both name (the report's id is
the game's object id; the ACMI writes it in hex): the median gap between a unit's spawn line and its first ACMI
frame; without such units, by the files' own times. The telemetry: when its tick is the report's tick (its arrival
clock minus tick/50 lands on the report's start within 3 s) by the tick itself, else by the arrival clock (median
over the packets, so network jitter does not move it).

The table (simtable.py, the Tacview table): every ACMI frame of every unit (all properties as columns; at most
`table_rate` rows a second per unit when set, events always), each row carrying the unit's state at that moment
from the report (Life, Health, Damage, Hits, InAir, crew counts, group, ammunition, fuel, ...); every report line
that has a place as an event row (every field as a `Rpt_<KEY>` column); every state change as a `state` event with
its cause; the telemetry's events of the own aircraft at its place. Side tables: `flight` (every telemetry and
motion sample), `units` (every unit, all its report fields), `objectives` (objectives, airfields, influence areas),
`events` (lines with no place), `chat`, `raw` (every line and datagram whole). `coverage.json`: exposed vs recorded.
"""

from __future__ import annotations

import bisect
import json
import math
import statistics
import struct
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from .. import __version__
from ..heat3d_simnear import COLUMNS as NEAR_COLUMNS, TableNear
from ..match_name import UNKNOWN_MAP, Name, game_folder, map_name, match_id
from ..simtable import SimTable, Schema, finish, hints, tangent_plane, write_match, write_raw, write_side
from . import RECORDER_VERSION
from . import acmi as acmi_mod
from . import geo
from .capture import SRC_MOTION, SRC_NOTE, SRC_TELEMETRY, read_capture
from .inventory import coverage
from .report import TICKS, Line, Mission, atype_name, ids, parse_line, triple, tuples
from .telemetry import EVENTS, decode_motion, decode_telemetry, indicator_columns

GAME = "il2"
SIM = "IL-2 Sturmovik: Great Battles"
GTYPES = {0: "Single", 1: "Cooperative", 2: "Dogfight"}
WEAPON_TAGS = {"weapon", "projectile", "shrapnel", "misc", "shell", "bomb", "rocket"}
#: Report keys that name the unit a line is about, in order of preference (unknown ATypes).
ID_KEYS = ("TID", "ID", "PID", "BOTID", "OBJID", "PLID", "AID")


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _is_weapon(type_tags: str) -> bool:
    return bool({t.strip().lower() for t in (type_tags or "").split("+")} & WEAPON_TAGS)


@dataclass
class Track:
    t: list[float] = field(default_factory=list)  # ACMI seconds
    lat: list[float] = field(default_factory=list)
    lon: list[float] = field(default_factory=list)
    alt: list[float] = field(default_factory=list)
    yaw: list[float] = field(default_factory=list)
    name: str = ""
    type: str = ""

    def at(self, t: float, slack: float = 2.0) -> tuple[float, float, float, float] | None:
        """(lat, lon, alt, yaw) at ACMI time t, linear between frames; None outside the track (+- slack)."""
        if not self.t or t < self.t[0] - slack or t > self.t[-1] + slack:
            return None
        i = bisect.bisect_left(self.t, t)
        if i <= 0:
            return self.lat[0], self.lon[0], self.alt[0], self.yaw[0]
        if i >= len(self.t):
            return self.lat[-1], self.lon[-1], self.alt[-1], self.yaw[-1]
        t0, t1 = self.t[i - 1], self.t[i]
        f = 0.0 if t1 <= t0 else (t - t0) / (t1 - t0)
        lerp = lambda a: a[i - 1] + (a[i] - a[i - 1]) * f  # noqa: E731
        return lerp(self.lat), lerp(self.lon), lerp(self.alt), self.yaw[i]


@dataclass
class UnitInfo:
    id: str
    fields: dict[str, str] = field(default_factory=dict)  # every report field of its 10/12 lines (last wins)
    type: str = ""
    country: str = ""
    name: str = ""
    parent: str = ""
    player: str = ""
    spawn_t: float | None = None
    end_t: float | None = None
    end: str = ""
    crew: list[str] = field(default_factory=list)


class States:
    """Every unit's states over time: `change(id, t, col, value, cause)`; `at(id, t)` the snapshot at t."""

    def __init__(self):
        self.cur: dict[str, dict[str, Any]] = {}
        self.timeline: dict[str, list[tuple[float, dict[str, Any]]]] = {}
        self.changes: list[tuple[str, float, str, Any, Any, str]] = []
        self.columns: dict[str, str] = {}

    def change(self, uid: str, t: float, col: str, value: Any, cause: str) -> None:
        if not uid or uid == "-1":
            return
        cur = self.cur.setdefault(uid, {})
        old = cur.get(col)
        if old == value:
            return
        cur[col] = value
        tl = self.timeline.setdefault(uid, [])
        if tl and tl[-1][0] == t:
            tl[-1] = (t, dict(cur))
        else:
            tl.append((t, dict(cur)))
        self.changes.append((uid, t, col, old, value, cause))
        self.columns.setdefault(col, "text" if isinstance(value, str) else "num")

    def get(self, uid: str, col: str, default=None):
        return self.cur.get(uid, {}).get(col, default)

    def at(self, uid: str, t: float) -> dict[str, Any]:
        tl = self.timeline.get(uid)
        if not tl:
            return {}
        i = _bisect_tl(tl, t)
        return tl[i - 1][1] if i > 0 else {}


def _time_key(r: dict) -> float:
    t = r.get("Time")
    return t if isinstance(t, (int, float)) and math.isfinite(t) else math.inf


def _cost_summary(notes: list[dict]) -> dict | None:
    """The listener's cost over the mission: its CPU share (mean and worst 10 s), datagrams, per-datagram time."""
    if not notes:
        return None
    wall = sum(n.get("wall_s", 0.0) for n in notes)
    cpu = sum(n.get("cpu_s", 0.0) for n in notes)
    return {"wall_s": round(wall, 3), "cpu_s": round(cpu, 4), "cpu_share_mean": round(cpu / wall, 6) if wall else None,
            "cpu_share_worst": max(n.get("cpu_share", 0.0) for n in notes),
            "datagrams": sum(n.get("datagrams", 0) for n in notes),
            "per_datagram_us_p99_worst": max(n.get("per_datagram_us", {}).get("p99", 0.0) for n in notes)}


def _bisect_tl(tl, t):
    lo, hi = 0, len(tl)
    while lo < hi:
        mid = (lo + hi) // 2
        if tl[mid][0] <= t:
            lo = mid + 1
        else:
            hi = mid
    return lo


def _inverse(proj, lat0: float, lon0: float, e: float, n: float) -> tuple[float, float]:
    """(lat, lon) whose tangent-plane east/north is (e, n): Newton steps."""
    r = 6378137.0
    lat = lat0 + math.degrees(n / r)
    lon = lon0 + math.degrees(e / (r * math.cos(math.radians(lat))))
    for _ in range(5):
        e0, n0 = proj(lat, lon)
        h = 1e-5
        e1, n1 = proj(lat + h, lon)
        e2, n2 = proj(lat, lon + h)
        a, b, c, d = (e1 - e0) / h, (e2 - e0) / h, (n1 - n0) / h, (n2 - n0) / h
        det = a * d - b * c
        if abs(det) < 1e-12:
            break
        de, dn = e - e0, n - n0
        lat += (d * de - b * dn) / det
        lon += (-c * de + a * dn) / det
    return lat, lon


# ------------------------------------------------------------------ inputs


def read_report(mission: Mission | None) -> tuple[list[Line], list[tuple[str, str]]]:
    if mission is None:
        return [], []
    lines, raw = [], []
    for f, text, ln in mission.parsed():
        raw.append((f, text))
        if ln is not None:
            lines.append(ln)
    return lines, raw


@dataclass
class Telemetry:
    samples: list[dict] = field(default_factory=list)  # {"arrival","tick","src", columns...}
    events: list[dict] = field(default_factory=list)  # {"arrival","tick","id","name", fields...}
    raw: list[tuple[str, str]] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)
    headers: list[dict] = field(default_factory=list)
    bad: int = 0
    indicators: set = field(default_factory=set)
    event_ids: set = field(default_factory=set)


def read_captures(paths: Iterable[Path], window: tuple[float, float] | None) -> Telemetry:
    tel = Telemetry()
    for p in paths:
        try:
            cap = read_capture(p)
        except (OSError, ValueError):
            continue
        tel.headers.append(cap.header | {"file": p.name, "cut_off_last_record": cap.cut})
        for arrival, src, data in cap.records:
            if src == SRC_NOTE:
                try:
                    tel.notes.append(json.loads(data) | {"file": p.name, "arrival": arrival})
                except ValueError:
                    pass
                continue
            if window and not (window[0] <= arrival <= window[1]):
                continue
            kind = {SRC_TELEMETRY: "telemetry", SRC_MOTION: "motion"}.get(src, "other")
            tick = struct.unpack_from("<I", data, 6 if src == SRC_TELEMETRY else 4)[0] if len(data) >= 10 else -1
            tel.raw.append((kind, f"{arrival:.6f} {tick} {data.hex()}"))
            try:
                if src == SRC_TELEMETRY:
                    pk = decode_telemetry(data)
                    cols: dict[str, Any] = {}
                    for iid, vals in pk.indicators.items():
                        cols |= indicator_columns(iid, vals)
                        tel.indicators.add(iid)
                    tel.samples.append({"arrival": arrival, "tick": pk.tick, "src": "telemetry"} | cols)
                    for eid, d in pk.events:
                        tel.event_ids.add(eid)
                        tel.events.append({"arrival": arrival, "tick": pk.tick, "id": eid,
                                           "name": EVENTS.get(eid, (f"EVENT_{eid}", ""))[0]} | d)
                elif src == SRC_MOTION:
                    tick, cols = decode_motion(data)
                    tel.samples.append({"arrival": arrival, "tick": tick, "src": "motion"} | cols)
                else:
                    tel.bad += 1
            except ValueError:
                tel.bad += 1
    return tel


def _segments(samples: list[dict]) -> list[list[dict]]:
    """Runs of samples whose tick goes on (a tick going back is a new mission or a restart)."""
    segs: list[list[dict]] = []
    last = None
    for s in sorted(samples, key=lambda s: s["arrival"]):
        if last is None or s["tick"] + 50 < last:
            segs.append([])
        segs[-1].append(s)
        last = s["tick"]
    return segs


def chat_lines(files: Iterable[Path]) -> list[tuple[str, str]]:
    out = []
    for p in files:
        try:
            for line in Path(p).read_text(encoding="utf-8", errors="replace").splitlines():
                out.append((Path(p).name, line))
        except OSError:
            continue
    return out


# ------------------------------------------------------------------ the conversion


@dataclass
class Options:
    table_rate: float = 0.0  # rows a second per unit from the ACMI (0 = every frame)
    level_dirs: list[Path] = field(default_factory=list)
    games: list[Path] = field(default_factory=list)
    map_hint: str | None = None
    by_map: bool = True


def game_out(out) -> Path:
    """`<out>/il2`, or `out` itself when it is the game's folder already (the library's `converted/il2`)."""
    out, g = Path(out), game_folder(GAME)
    return out if out.name == g else out / g


def convert(mission: Mission | None, acmi_path: Path | None, captures: list[Path], out: Path,
            opts: Options | None = None, chat_files: Iterable[Path] = (), log: Callable[[str], None] = print) -> Path:
    opts = opts or Options()
    out = Path(out)
    report_lines, report_raw = read_report(mission)
    if not report_lines and acmi_path is None and not captures:
        raise ValueError("nothing to convert: no mission report, ACMI or capture")

    # ---------------------------------------------------------- the report: start, units, coalitions
    start: dict[str, str] = {}
    version = None
    countries: dict[str, str] = {}
    units: dict[str, UnitInfo] = {}
    for ln in report_lines:
        if ln.atype == 0 and not start:
            start = dict(ln.fields)
            for pair in ln.get("CNTRS").split(","):
                c, _, s = pair.partition(":")
                if c.strip():
                    countries[c.strip()] = s.strip()
        elif ln.atype == 15:
            version = ln.get("VER")
        if ln.atype in (10, 12):
            uid = ln.get("PID") if ln.atype == 10 else ln.get("ID")
            if not uid:
                continue
            u = units.setdefault(uid, UnitInfo(uid))
            u.fields.update(ln.fields)
            u.type = ln.get("TYPE") or u.type
            u.country = ln.get("COUNTRY") or u.country
            if ln.atype == 12:
                u.name = ln.get("NAME") or u.name
                u.parent = ln.get("PID") if ln.get("PID") not in ("", "-1") else u.parent
            else:
                u.player = ln.get("NAME") or u.player
                bot = ln.get("PLID")
                if bot:
                    b = units.setdefault(bot, UnitInfo(bot))
                    b.parent = uid
                    b.player = u.player
            if u.spawn_t is None:
                u.spawn_t = ln.t
    for u in units.values():
        if u.parent and u.parent in units and u.id not in units[u.parent].crew:
            units[u.parent].crew.append(u.id)
    report_start = mission.started if mission else None
    last_t = report_lines[-1].t if report_lines else 0.0

    # ---------------------------------------------------------- the ACMI, first pass: tracks, kinds, globals
    tracks: dict[str, Track] = {}
    first_seen: dict[str, float] = {}
    globs: dict[str, str] = {}
    prop_kind: dict[str, str] = {}
    acmi_times: list[float] = []
    frames: dict[str, int] = {}
    if acmi_path is not None:
        for rec in acmi_mod.records(acmi_mod.open_lines(acmi_path)):
            if rec.kind == "global":
                globs.update(rec.changed)
            elif rec.kind == "pos" and rec.obj is not None:
                o = rec.obj
                uid = str(int(o.id, 16)) if all(c in "0123456789abcdef" for c in o.id) else o.id
                for k, v in rec.changed.items():
                    if k == "T":
                        continue
                    if prop_kind.get(k) != "text":
                        prop_kind[k] = "num" if _num(v) is not None else "text"
                first_seen.setdefault(uid, rec.t)
                frames[uid] = frames.get(uid, 0) + 1
                if o.t[0] is None or o.t[1] is None:
                    continue
                tr = tracks.get(uid)
                weapon = _is_weapon(o.props.get("Type", ""))
                if tr is None:
                    tr = tracks[uid] = Track(name=o.props.get("Name", ""), type=o.props.get("Type", ""))
                if weapon and len(tr.t) >= 2:
                    tr.t[-1], tr.lat[-1], tr.lon[-1] = rec.t, o.t[1], o.t[0]
                    tr.alt[-1], tr.yaw[-1] = o.t[2] or 0.0, o.t[5] or 0.0
                    continue
                if tr.t and tr.t[-1] == rec.t:
                    tr.t.pop(); tr.lat.pop(); tr.lon.pop(); tr.alt.pop(); tr.yaw.pop()  # noqa: E702
                tr.t.append(rec.t)
                tr.lat.append(o.t[1])
                tr.lon.append(o.t[0])
                tr.alt.append(o.t[2] or 0.0)
                tr.yaw.append(o.t[5] or 0.0)
            elif rec.kind == "time":
                acmi_times.append(rec.t)
    acmi_base_file = acmi_mod.recording_time(globs)

    # ---------------------------------------------------------- one clock
    align: dict[str, Any] = {}
    base = report_start if report_start is not None else (acmi_base_file if acmi_base_file is not None else None)
    acmi_base = None
    if acmi_path is not None:
        gaps = [first_seen[u] - units[u].spawn_t for u in units if u in first_seen and units[u].spawn_t is not None]
        if base is not None and len(gaps) >= 3:
            acmi_base = base - statistics.median(gaps)
            spread = statistics.median(abs(g - statistics.median(gaps)) for g in gaps)
            align["acmi"] = {"by": "units in both (spawn line vs first frame)", "units": len(gaps),
                             "median_abs_dev_s": round(spread, 3)}
        elif acmi_base_file is not None:
            acmi_base = acmi_base_file
            if base is not None:
                # RecordingTime may be local time marked Z: the reading nearer the report's start wins.
                off = datetime.fromtimestamp(acmi_base_file).astimezone().utcoffset()
                local = acmi_base_file - (off.total_seconds() if off is not None else 0.0)
                if abs(local - base) < abs(acmi_base_file - base):
                    acmi_base = local
            align["acmi"] = {"by": "RecordingTime", "offset_to_report_s": None if base is None else round(acmi_base - base, 3)}
        else:
            acmi_base = base or Path(acmi_path).stat().st_mtime
            align["acmi"] = {"by": "report start (no RecordingTime)"}
        if base is None:
            base = acmi_base

    window = None
    if base is not None:
        end = base + max(last_t, (acmi_times[-1] if acmi_times else 0.0) + ((acmi_base or base) - base))
        window = (base - 60.0, end + 60.0)
    tel = read_captures(captures, window)
    tel_clock = []
    for seg in _segments([s for s in tel.samples if s["src"] == "telemetry"] or tel.samples):
        offs = [s["arrival"] - s["tick"] / TICKS for s in seg]
        tb = statistics.median(offs)
        same = base is not None and report_lines and abs(tb - base) < 3.0
        tel_clock.append((seg[0]["arrival"], seg[-1]["arrival"], base if same else tb, "report tick" if same else "arrival clock",
                          round(statistics.median(abs(o - tb) for o in offs), 4)))
    if base is None:
        base = tel_clock[0][2] if tel_clock else (tel.samples[0]["arrival"] if tel.samples else 0.0)
    align["telemetry"] = [{"from": a, "to": b, "by": how, "jitter_median_s": j} for a, b, _c, how, j in tel_clock]

    def tel_time(s: dict) -> float:
        for a, b, tb, _how, _j in tel_clock:
            if a - 1 <= s["arrival"] <= b + 1:
                return tb + s["tick"] / TICKS
        return s["arrival"]

    def acmi_unix(t: float) -> float:
        return (acmi_base if acmi_base is not None else base) + t

    def report_unix(t: float) -> float:
        return base + t

    def to_acmi_t(unix: float) -> float:
        return unix - (acmi_base if acmi_base is not None else base)

    # ---------------------------------------------------------- where: theatre, origin, game metres -> lat/lon
    frames_found = geo.level_frames(geo.level_dirs([str(p) for p in opts.level_dirs]))
    map_folder = opts.map_hint or geo.mission_map(opts.games, start.get("MFILE", ""))
    lf = geo.frame_for_map(frames_found, map_folder or "")
    lats = [tr.lat[len(tr.lat) // 2] for tr in tracks.values() if tr.lat and not _is_weapon(tr.type)]
    lons = [tr.lon[len(tr.lon) // 2] for tr in tracks.values() if tr.lon and not _is_weapon(tr.type)]
    theatre = None
    if lats:
        theatre = geo.theatre_at(statistics.median(lats), statistics.median(lons))
    if theatre is None and lf is not None:
        theatre = geo.theatre_at(*lf.centre())
    if theatre is None and map_folder:
        theatre = geo.theatre_by_map(map_folder)
    first_fix = (lats[0], lons[0]) if lats else (lf.centre() if lf else None)
    origin = geo.geo_origin(theatre, first_fix)
    proj = tangent_plane(origin["lat0"], origin["lon0"]) if origin else None

    pairs = []
    if tracks and origin:
        for ln in report_lines:
            p = ln.pos
            if p is None:
                continue
            uid = ln.get("TID") if ln.atype in (2, 3) else ln.get("PID") if ln.atype in (4, 5, 6, 10) else ln.get("ID")
            tr = tracks.get(uid or "")
            if tr is None or _is_weapon(tr.type):
                continue
            w = tr.at(to_acmi_t(report_unix(ln.t)), slack=0.5)
            if w:
                pairs.append((p[0], p[1], p[2], w[0], w[1], w[2]))
    gfit = geo.fit(pairs, (origin["lat0"], origin["lon0"])) if pairs else None
    if gfit is not None and gfit.rms > 250.0:
        gfit = None
    if gfit is not None:
        frame = {"name": "acmi-fit", "pairs": gfit.pairs, "rms_m": round(gfit.rms, 2), "altitude_offset_m": round(gfit.dy, 2)}
    elif lf is not None:
        frame = {"name": "level-corners", "map": lf.map, "sea_level_m": lf.sea}
    elif origin:
        frame = {"name": "acmi-only", "note": "report places without a track are not placed (no level JSON for the map)"}
    else:
        frame = {"name": "game-metres", "note": "X = game z (east), Y = game x (north), Altitude = game y; no geo"}

    def place_game(x: float, y: float, z: float) -> tuple[float, float, float, float, float] | None:
        """(X, Y, Altitude, lat, lon) of game metres."""
        if gfit is not None:
            e, n = gfit.east_north(x, z)
            lat, lon = _inverse(proj, origin["lat0"], origin["lon0"], e, n)
            return e, n, y + gfit.dy, lat, lon
        if lf is not None and proj is not None:
            lat, lon = lf.latlon(x, z)
            e, n = proj(lat, lon)
            return e, n, y - (lf.sea or 0.0), lat, lon
        if origin is None:
            return z, x, y, math.nan, math.nan
        return None

    def place_unit(uid: str, unix: float) -> tuple[float, float, float, float, float, float] | None:
        """(X, Y, Altitude, lat, lon, heading) of a unit (or its vehicle, for a bot) from its track."""
        for u in (uid, units.get(uid, UnitInfo("")).parent):
            tr = tracks.get(u or "")
            if tr is None:
                continue
            w = tr.at(to_acmi_t(unix))
            if w and proj is not None:
                e, n = proj(w[0], w[1])
                return e, n, w[2], w[0], w[1], w[3]
        return None

    # ---------------------------------------------------------- states and event rows from the report
    st = States()
    rows: list[dict] = []
    events_side: list[dict] = []
    objectives: list[dict] = []
    seen_atypes: dict[str, dict] = {}
    players: dict[str, dict] = {}
    last_pos: dict[str, tuple] = {}

    def coalition(country: str) -> str:
        s = countries.get(str(country or ""))
        return {"1": "Allies", "2": "Axis"}.get(s or "", f"Coalition {s}" if s and s != "0" else "")

    def rpt(ln: Line) -> dict:
        d = {"AType": float(ln.atype), "ATypeName": ln.name, "ReportTick": float(ln.tick)}
        for k, v in ln.fields.items():
            n = _num(v)
            d[f"Rpt_{k}"] = n if n is not None and k not in ("TYPE", "NAME", "LOGIN", "SKIN", "COUNTRY", "IDS",
                                                               "MFILE", "MID", "SETTS", "USERID", "USERNICKID") else v
        return d

    def event_row(ln: Line | None, unix: float, uid: str, event: str, extra: dict, pos=None) -> None:
        where, src = None, ""
        if pos is not None:
            where = place_game(*pos)
            if where is not None:
                where, src = (*where, math.nan), "report"
        if where is None:
            where, src = place_unit(uid, unix), "track"
        if where is None and uid in last_pos:
            where, src = last_pos[uid], "last-known"
        u = units.get(uid)
        base_row = {"Time": unix, "Object": uid, "Event": event, "Inferred": ""}
        if u is not None:
            base_row |= {"Name": u.type or u.name, "Country": u.country, "Coalition": coalition(u.country),
                         "Pilot": u.player}
        if ln is not None:
            base_row |= rpt(ln)
        base_row |= extra
        if where is None:
            events_side.append(base_row)
            return
        last_pos[uid] = where
        base_row |= {"X": where[0], "Y": where[1], "Altitude": where[2], "Latitude": where[3], "Longitude": where[4],
                     "PlaceFrom": src}
        if not math.isnan(where[5]):
            base_row["Heading"] = where[5]
        rows.append(base_row)

    def crew_change(parent: str, t: float, col: str, delta: int, cause: str) -> None:
        if parent:
            st.change(parent, t, col, (st.get(parent, col, 0) or 0) + delta, cause)

    for u in units.values():
        if u.spawn_t is not None:
            pass
    for ln in report_lines:
        t = ln.t
        unix = report_unix(t)
        a = ln.atype
        name = ln.name
        cause = f"{name} (AType {a}, line {ln.n + 1})"
        s = seen_atypes.setdefault(str(a), {"name": name, "lines": 0, "fields": []})
        s["lines"] += 1
        for k in ln.fields:
            if k not in s["fields"]:
                s["fields"].append(k)
        if a == 1:
            tid, aid = ln.get("TID"), ln.get("AID")
            st.change(tid, t, "Hits", (st.get(tid, "Hits", 0) or 0) + 1, cause)
            st.change(tid, t, "LastHitBy", aid, cause)
            st.change(tid, t, "LastWeapon", ln.get("AMMO"), cause)
            par = units.get(tid, UnitInfo("")).parent
            if par:
                crew_change(par, t, "CrewHit", 1, cause)
            event_row(ln, unix, tid, "hit", {"Shooter": aid, "Target": tid, "Weapon": ln.get("AMMO")})
        elif a == 2:
            tid, aid = ln.get("TID"), ln.get("AID")
            dmg = ln.num("DMG", 0.0) or 0.0
            total = (st.get(tid, "Damage", 0.0) or 0.0) + dmg
            st.change(tid, t, "Damage", round(total, 6), cause)
            st.change(tid, t, "Health", round(max(0.0, 1.0 - total), 6), cause)
            st.change(aid, t, "DamageDealt", round((st.get(aid, "DamageDealt", 0.0) or 0.0) + dmg, 6), cause)
            event_row(ln, unix, tid, "damage", {"Shooter": aid, "Target": tid, "DamageShare": dmg}, ln.pos)
        elif a == 3:
            tid, aid = ln.get("TID"), ln.get("AID")
            st.change(tid, t, "Life", "destroyed", cause)
            if aid not in ("", "-1"):
                st.change(aid, t, "Kills", (st.get(aid, "Kills", 0) or 0) + 1, cause)
            u = units.get(tid)
            if u is not None:
                u.end_t, u.end = t, "destroyed"
                if u.parent:
                    crew_change(u.parent, t, "CrewKilled", 1, cause)
                    if st.get(tid, "CrewState") not in ("bailed-out",):
                        crew_change(u.parent, t, "CrewAboard", -1, cause)
                    st.change(tid, t, "CrewState", "killed", cause)
            event_row(ln, unix, tid, "kill" if aid not in ("", "-1") else "death",
                      {"Shooter": "" if aid == "-1" else aid, "Target": tid}, ln.pos)
        elif a == 4:
            pid = ln.get("PID")
            for k, col in (("BUL", "Bullets"), ("SH", "Shells"), ("BOMB", "Bombs"), ("RCT", "Rockets")):
                if ln.get(k):
                    st.change(pid, t, col, ln.num(k), cause)
            st.change(pid, t, "SortieEnded", 1.0, cause)
            event_row(ln, unix, pid, "sortie-end", {"Pilot": units.get(pid, UnitInfo("")).player}, ln.pos)
        elif a in (5, 6):
            pid = ln.get("PID")
            st.change(pid, t, "InAir", 1.0 if a == 5 else 0.0, cause)
            event_row(ln, unix, pid, "takeoff" if a == 5 else "landing", {}, ln.pos)
        elif a == 8:
            oid = ln.get("OBJID")
            d = rpt(ln) | {"Time": unix, "Kind": "objective", "Id": oid}
            p = ln.pos and place_game(*ln.pos)
            if p:
                d |= {"X": p[0], "Y": p[1], "Altitude": p[2], "Latitude": p[3], "Longitude": p[4]}
            objectives.append(d)
            event_row(ln, unix, f"objective:{oid}", "objective",
                      {"Name": f"objective {oid}", "Coalition": {"1": "Allies", "2": "Axis"}.get(ln.get("COAL"), "")},
                      ln.pos)
        elif a == 9:
            aid = ln.get("AID")
            key = f"airfield:{aid}"
            st.change(key, t, "Country", ln.get("COUNTRY"), cause)
            st.change(key, t, "Coalition", coalition(ln.get("COUNTRY")), cause)
            d = rpt(ln) | {"Time": unix, "Kind": "airfield", "Id": aid}
            p = ln.pos and place_game(*ln.pos)
            if p:
                d |= {"X": p[0], "Y": p[1], "Altitude": p[2], "Latitude": p[3], "Longitude": p[4]}
            objectives.append(d)
            event_row(ln, unix, key, "airfield", {"Name": f"airfield {aid}", "Country": ln.get("COUNTRY"),
                                                  "Coalition": coalition(ln.get("COUNTRY")),
                                                  "Type": "Ground+Static+Building+Aerodrome"}, ln.pos)
        elif a == 10:
            pid, bot = ln.get("PID"), ln.get("PLID")
            st.change(pid, t, "Life", "alive", cause)
            st.change(pid, t, "Health", 1.0, cause)
            st.change(pid, t, "IsPlayer", 1.0 if ln.get("ISPL", "1") != "0" else 0.0, cause)
            st.change(pid, t, "InAir", float(ln.int("INAIR", 0) or 0) if ln.get("INAIR") else None, cause)
            for k, col in (("BUL", "Bullets"), ("SH", "Shells"), ("BOMB", "Bombs"), ("RCT", "Rockets"),
                           ("FUEL", "Fuel"), ("PAYLOAD", "Payload"), ("WM", "WeaponMods"), ("FIELD", "Airfield"),
                           ("FORM", "Formation")):
                if ln.get(k):
                    st.change(pid, t, col, ln.num(k) if col != "Airfield" else ln.get(k), cause)
            if ln.get("SKIN"):
                st.change(pid, t, "Skin", ln.get("SKIN"), cause)
            if bot:
                st.change(bot, t, "CrewState", "aboard", cause)
                crew_change(pid, t, "CrewAboard", 1, cause)
            players.setdefault(ln.get("NAME"), {"name": ln.get("NAME"), "login": ln.get("LOGIN"), "planes": []})[
                "planes"].append({"id": pid, "type": ln.get("TYPE"), "t": t})
            event_row(ln, unix, pid, "spawn", {"Type": "Air+FixedWing", "Pilot": ln.get("NAME")}, ln.pos)
        elif a == 11:
            gid, lid = ln.get("GID"), ln.get("LID")
            for m in ids(ln.get("IDS")):
                st.change(m, t, "Group", gid, cause)
                st.change(m, t, "GroupLeader", 1.0 if m == lid else 0.0, cause)
            events_side.append({"Time": unix, "Event": name} | rpt(ln))
        elif a == 12:
            uid = ln.get("ID")
            u = units.get(uid)
            st.change(uid, t, "Life", "alive", cause)
            st.change(uid, t, "Health", 1.0, cause)
            par = ln.get("PID")
            if par not in ("", "-1"):
                st.change(uid, t, "CrewState", "aboard", cause)
                crew_change(par, t, "CrewAboard", 1, cause)
            event_row(ln, unix, uid, "spawn", {"Name": ln.get("TYPE"), "Parent": par if par != "-1" else ""}, ln.pos)
        elif a in (13, 14):
            aid = ln.get("AID")
            d = rpt(ln) | {"Time": unix, "Kind": "influence-area" if a == 13 else "influence-boundary", "Id": aid}
            if a == 14:
                pts = tuples(ln.get("BP"))
                d["Points"] = json.dumps(pts)
                if proj is not None and (gfit is not None or lf is not None):
                    ll = [place_game(p[0], p[1] if len(p) > 2 else 0.0, p[-1]) for p in pts if len(p) >= 2]
                    d["PointsLatLon"] = json.dumps([[round(q[3], 7), round(q[4], 7)] for q in ll if q])
            else:
                st.change(f"area:{aid}", t, "Enabled", ln.num("ENABLED"), cause)
            objectives.append(d)
        elif a == 16:
            bot = ln.get("BOTID")
            u = units.get(bot)
            prev = st.get(bot, "CrewState")
            st.change(bot, t, "CrewState", "removed" if prev in (None, "aboard") else f"{prev}, removed", cause)
            st.change(bot, t, "Life", st.get(bot, "Life") or "removed", cause)
            if u is not None and u.parent and prev == "aboard":
                crew_change(u.parent, t, "CrewAboard", -1, cause)
            if u is not None and not u.end:
                u.end_t, u.end = t, "removed"
            event_row(ln, unix, bot, "despawn", {}, ln.pos)
        elif a == 17:
            event_row(ln, unix, ln.get("ID"), "position", {}, ln.pos)
        elif a == 18:
            bot, par = ln.get("BOTID"), ln.get("PARENTID")
            st.change(bot, t, "CrewState", "bailed-out", cause)
            crew_change(par, t, "CrewBailed", 1, cause)
            crew_change(par, t, "CrewAboard", -1, cause)
            event_row(ln, unix, bot, "eject", {"Parent": par}, ln.pos)
        elif a in (20, 21):
            events_side.append({"Time": unix, "Event": "join" if a == 20 else "leave"} | rpt(ln))
        elif a in (0, 7, 15, 19):
            events_side.append({"Time": unix, "Event": name} | rpt(ln))
        else:
            uid = next((ln.get(k) for k in ID_KEYS if ln.get(k) not in ("", "-1")), "")
            if ln.get("OBJID") or ln.get("RAD"):
                objectives.append(rpt(ln) | {"Time": unix, "Kind": name, "Id": ln.get("OBJID")})
            if uid or ln.pos:
                event_row(ln, unix, uid or f"{name}:{ln.n}", name, {}, ln.pos)
            else:
                events_side.append({"Time": unix, "Event": name} | rpt(ln))

    # state changes as events
    for uid, t, col, old, new, cause in st.changes:
        event_row(None, report_unix(t), uid, "state",
                  {"Detail": f"{col}: {'' if old is None else old} -> {'' if new is None else new}",
                   "StateColumn": col, "StateCause": cause})

    # ---------------------------------------------------------- telemetry: the own aircraft
    focus_name = next((e.get("text", "") for e in tel.events if e["id"] == 0), "")
    client = next((e.get("player", "") for e in tel.events if e["id"] == 13), "")
    own = ""
    planes = [u for u in units.values() if u.fields.get("PLID")]
    if client:
        own = next((u.id for u in planes if u.player == client), "")
    if not own and len(planes) == 1:
        own = planes[0].id
    if not own and focus_name:
        own = next((u for u, tr in tracks.items() if tr.name == focus_name), "")
    flight_rows = []
    by_tick: dict[tuple[float, int], dict] = {}
    for s in tel.samples:
        unix = tel_time(s)
        key = (round(unix - s["tick"] / TICKS, 1), s["tick"])
        r = by_tick.get(key)
        if r is None:
            r = by_tick[key] = {"Time": unix, "Tick": float(s["tick"]), "Object": own or "own", "Arrival": s["arrival"]}
            flight_rows.append(r)
        r |= {k: v for k, v in s.items() if k not in ("arrival", "tick", "src")}
    flight_rows.sort(key=lambda r: r["Time"])
    flight_t = [r["Time"] for r in flight_rows]
    for e in tel.events:
        unix = tel_time(e)
        eid = e["id"]
        word = EVENTS.get(eid, ("", f"telemetry-{eid}"))[1]
        extra = {"TelemetryEvent": e["name"], "TelemetryTick": float(e["tick"])}
        for k, v in e.items():
            if k in ("arrival", "tick", "id", "name"):
                continue
            col = "Tel_" + "".join(p.capitalize() for p in k.split("_"))
            extra[col] = v
        if eid == 4 or eid == 5:
            extra["Weapon"] = "rocket" if e.get("rocket") else "bomb"
        if eid in (0, 1, 2, 3, 10, 11, 12, 13, 14):
            events_side.append({"Time": unix, "Object": own, "Event": word} | extra)
            continue
        event_row(None, unix, own or "own", word, extra)

    # ---------------------------------------------------------- the table
    out.mkdir(parents=True, exist_ok=True)
    stem_tmp = Path(tempfile.mkdtemp(prefix=".heat3d-il2-", dir=str(out)))
    started = base
    gnum = _num(start.get("GTYPE"))
    gtype = int(gnum) if gnum is not None else None
    mode = GTYPES.get(gtype, f"GType-{gtype}") if gtype is not None else "unknown-mode"
    server = next((e.get("text") for e in tel.events if e["id"] == 11), None)
    if server or any(e["id"] == 10 for e in tel.events):
        mtype = "Client"
    elif report_lines and not tel.samples and "multiplayer" in start.get("MFILE", "").lower():
        mtype = "Server"
    elif report_lines or tel.samples:
        mtype = "Single-Player"
    else:
        mtype = "unknown-type"
    mname = map_name(GAME, theatre.name if theatre else map_folder) if (theatre or map_folder) else UNKNOWN_MAP
    source = mission.stamp if mission else (Path(acmi_path).stem if acmi_path else
                                            datetime.fromtimestamp(started).strftime("%Y-%m-%d_%H-%M-%S"))
    name = Name(mname, mode, mtype, match_id(GAME, source, started))
    stem = str(name)

    own_cols: list[str] = sorted({k for r in flight_rows for k in r if k not in ("Time", "Tick", "Object", "Arrival")})
    schema = Schema()
    for r in rows:
        schema.see(r)
    for col, kind in st.columns.items():
        schema.see({col: 0.0 if kind == "num" else "x"})
    for k, kind in prop_kind.items():
        schema.see({k: 0.0 if kind == "num" else "x"})
    schema.see({"AGL": 0.0, "AcmiId": "x", "Event": "x", "Inferred": "x", "Country": "x", "Pilot": "x",
                "Group": "x", "Coalition": "x", "Color": "x", "Name": "x", "Type": "x", "ReportId": "x"})
    for c in own_cols:
        schema.see({c: 0.0})
    # Whom a recorded shell, bomb or rocket narrowly missed (heat3d_simnear.py); never a unit the report says was hit then.
    near = TableNear()
    if acmi_path is not None and proj is not None:
        schema.see(NEAR_COLUMNS)
        for r in rows:
            if r.get("Event") in ("hit", "damage", "kill") and r.get("Target"):
                near.struck_by(str(r["Target"]), r["Time"])
    footer = {"sim": SIM, "recorder": RECORDER_VERSION, "converter": f"heat3d-il2 {__version__}",
              "rates": {}, "cost": [n["cost"] for n in tel.notes if "cost" in n], "alignment": align, "frame": frame}
    extra_cols = [c for c in schema.columns() if c not in ("Time", "X", "Y", "Altitude", "Object")]
    if origin:
        hint = hints(origin, extra_cols)
    else:
        hint = hints({"lat0": 0.0, "lon0": 0.0}, extra_cols)
        hint.pop("geo", None)
    table_path = stem_tmp / f"{stem}.parquet"

    # the rates the sources really had
    def median_rate(ts: list[float]) -> float | None:
        d = [b - a for a, b in zip(ts, ts[1:]) if b > a]
        return round(1.0 / statistics.median(d), 3) if d else None

    air = [tr for tr in tracks.values() if "air" in tr.type.lower() and len(tr.t) > 5]
    tel_ts = [r["Time"] for r in flight_rows]
    footer["rates"] = {
        "acmi_frames_per_s_per_unit": median_rate(max(air, key=lambda tr: len(tr.t)).t) if air else None,
        "telemetry_hz": median_rate(tel_ts),
        "report": "events at their own tick (1/50 s)",
        "table_rate_setting": opts.table_rate or "every frame",
        "telemetry_decimation": [h.get("decimation") for h in tel.headers],
    }
    w = SimTable(table_path, schema, hint, footer)
    for r in rows:
        w.add(r)
    kept_rows = len(rows)
    if acmi_path is not None and proj is not None:
        min_dt = 1.0 / opts.table_rate if opts.table_rate and opts.table_rate > 0 else 0.0
        last_kept: dict[str, float] = {}
        report_spawned = {u for u in units if units[u].spawn_t is not None}
        own_i = 0
        for rec in acmi_mod.records(acmi_mod.open_lines(acmi_path)):
            if rec.kind not in ("pos", "remove") or rec.obj is None:
                continue
            o = rec.obj
            uid = str(int(o.id, 16)) if all(c in "0123456789abcdef" for c in o.id) else o.id
            if o.t[0] is None or o.t[1] is None:
                continue
            unix = acmi_unix(rec.t)
            event = ""
            if rec.kind == "remove":
                event = "despawn"
            elif rec.new and uid not in report_spawned:
                event = "spawn"
            elif min_dt and set(rec.changed) <= {"T", "AGL"} and unix - last_kept.get(uid, -1e18) < min_dt:
                continue
            last_kept[uid] = unix
            e, n = proj(o.t[1], o.t[0])
            row = {"Time": unix, "X": e, "Y": n, "Altitude": o.t[2], "Latitude": o.t[1], "Longitude": o.t[0],
                   "Roll": o.t[3], "Pitch": o.t[4], "Heading": o.t[5], "Object": uid, "AcmiId": o.id,
                   "Event": event, "Inferred": ""}
            for k, v in o.props.items():
                row[k] = (_num(v) if prop_kind.get(k) == "num" else v)
            u = units.get(uid)
            if u is not None:
                row |= {"ReportId": uid, "Country": u.country, "Pilot": u.player}
                if u.country and not row.get("Coalition"):
                    row["Coalition"] = coalition(u.country)
            row |= st.at(uid, unix - base)
            if uid == own and flight_t:
                own_i = bisect.bisect_left(flight_t, unix)
                best = min((j for j in (own_i - 1, own_i) if 0 <= j < len(flight_t)),
                           key=lambda j: abs(flight_t[j] - unix))
                if abs(flight_t[best] - unix) <= 0.1:
                    row |= {k: v for k, v in flight_rows[best].items() if k in own_cols}
            w.add(row)
            kept_rows += 1
            for r in near.see(row):
                w.add(r)
        for r in near.finish():
            w.add(r)
    n_rows = w.close()
    log(f"table: {n_rows} rows")

    # ---------------------------------------------------------- side tables, match document
    unit_rows = []
    for uid in sorted(set(units) | set(tracks), key=lambda x: (len(x), x)):
        u = units.get(uid, UnitInfo(uid))
        tr = tracks.get(uid)
        d = {"Object": uid, "Type": u.type, "Name": u.name or (tr.name if tr else ""), "Country": u.country,
             "Coalition": coalition(u.country), "Parent": u.parent, "Pilot": u.player, "Crew": ",".join(u.crew),
             "SpawnTime": report_unix(u.spawn_t) if u.spawn_t is not None else (acmi_unix(tr.t[0]) if tr and tr.t else None),
             "EndTime": report_unix(u.end_t) if u.end_t is not None else (acmi_unix(tr.t[-1]) if tr and tr.t else None),
             "End": u.end, "AcmiType": tr.type if tr else "", "AcmiName": tr.name if tr else "",
             "AcmiFrames": frames.get(uid, 0), "InReport": 1.0 if uid in units else 0.0,
             "InAcmi": 1.0 if uid in tracks else 0.0}
        d |= {f"Rpt_{k}": v for k, v in u.fields.items()}
        d |= {f"Final_{k}": v for k, v in st.cur.get(uid, {}).items()}
        unit_rows.append(d)
    matched = [uid for uid in units if uid in tracks]
    name_ok = [uid for uid in matched if units[uid].type and tracks[uid].name
               and units[uid].type.lower() == tracks[uid].name.lower()]
    for g, v in globs.items():
        events_side.append({"Time": acmi_unix(0.0), "Event": "acmi-global", "Detail": f"{g}={v}"})
    chats = chat_lines(chat_files)
    for f, line in chats:
        events_side.append({"Time": math.nan, "Event": "chat", "Detail": line, "File": f})

    write_side(stem_tmp, stem, "flight", [{k: v for k, v in r.items()} for r in flight_rows])
    write_side(stem_tmp, stem, "units", unit_rows)
    write_side(stem_tmp, stem, "objectives", objectives)
    write_side(stem_tmp, stem, "events", sorted(events_side, key=_time_key))
    write_side(stem_tmp, stem, "chat", [{"File": f, "Line": line} for f, line in chats])

    def raw_lines():
        yield from report_raw
        if acmi_path is not None:
            for line in acmi_mod.open_lines(acmi_path):
                yield (Path(acmi_path).name, line)
        yield from tel.raw
        for n in tel.notes:
            yield ("recorder", json.dumps(n))
        yield from chats

    write_raw(stem_tmp, stem, raw_lines())
    observed = {"report_atypes": seen_atypes, "indicators": sorted(tel.indicators), "events": sorted(tel.event_ids),
                "acmi_properties": sorted(prop_kind), "acmi_globals": sorted(globs)}
    cov = coverage(observed)
    (stem_tmp / f"{stem}.coverage.json").write_text(json.dumps(cov, indent=1, ensure_ascii=False), encoding="utf-8")
    cost = {"notes": footer["cost"], "summary": _cost_summary(footer["cost"])}
    doc = {
        "format": "heat3d-sim-recording", "version": 1, "game": GAME, "sim": SIM,
        "map": mname, "map_folder": map_folder, "theatre": theatre.id if theatre else None, "geo": origin,
        "frame": frame, "mission": start.get("MFILE"), "mission_start": start, "log_version": version,
        "started": datetime.fromtimestamp(started, tz=timezone.utc).isoformat(), "mode": mode, "type": mtype,
        "aircraft": next((u.type for u in units.values() if u.id == own), focus_name or None),
        "own_object": own or None, "players": list(players.values()), "server": server,
        "sources": {"report": [p.name for p in mission.pieces] if mission else [],
                    "acmi": Path(acmi_path).name if acmi_path else None,
                    "captures": [h.get("file") for h in tel.headers], "chat": sorted({f for f, _ in chats})},
        "selfCheck": {"aim": near.check()},
        "rates": footer["rates"], "recorder_cost": cost, "alignment": align,
        "ids": {"report_units": len(units), "acmi_units": len(tracks), "in_both": len(matched),
                "same_name_in_both": len(name_ok)},
        "counts": {"table_rows": n_rows, "report_lines": len(report_lines), "state_changes": len(st.changes),
                   "telemetry_samples": len(flight_rows), "telemetry_events": len(tel.events),
                   "bad_datagrams": tel.bad, "events_without_place": len(events_side)},
        "coverage": {"report_atypes_seen": sorted(int(a) for a in seen_atypes),
                     "telemetry_indicators_seen": sorted(tel.indicators),
                     "telemetry_events_seen": sorted(tel.event_ids),
                     "acmi_properties_seen": sorted(prop_kind),
                     "not_exposed": [x["what"] for x in cov["not_exposed"]]},
    }
    write_match(stem_tmp, stem, doc)
    info = {"game": GAME, "source": source, "converter": {"name": "heat3d-il2 recorder", "version": RECORDER_VERSION},
            "match": stem, "map": mname, "mode": mode, "started": doc["started"]}
    path = finish(stem_tmp, stem, info, name, game_out(out), by_map=opts.by_map)
    try:
        stem_tmp.rmdir()
    except OSError:
        pass
    return path
