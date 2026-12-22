"""
The game's two UDP outputs, as its own specs describe them (shipped with the game:
`<game>/Doc/UDP_Output/Il2_TeleOutput.pdf` "Telemetry output of IL2 v4.003" rev. 1.3 and `Il2_MotionOutput.pdf`
"Motion device output of IL2 v3.012" rev. 1.0). Both run at the simulation's 50 Hz / `decimation`.

Telemetry (`[KEY = telemetrydevice]`), little-endian:

    DWORD Packet_ID 0x54000101, WORD Size, DWORD Tick (1/50 s),
    BYTE Indicators_Count, then {WORD id, BYTE n, n x float32},
    BYTE Events_Count,     then {WORD id, BYTE size, size bytes}

Motion (`[KEY = motiondevice]`): DWORD 0x494C0100, DWORD Tick, float Yaw, Pitch, Roll (rad, world),
Spin x/y/z (rad/s, body), Acc x/y/z (m/s^2, body).

Decoding is generic: an indicator or event id the spec does not list is kept with its values or bytes
(`indicator_<id>`, `event_<id>` with `hex`), so a game update that adds one is recorded without a code change.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import Any

TELEMETRY_ID = 0x54000101
MOTION_ID = 0x494C0100

#: id -> (spec name, column stem, unit, how many values): every indicator of the spec (rev 1.3).
INDICATORS = {
    0: ("ENG_RPM", "EngineRPM", "rev/min", "one per engine"),
    1: ("ENG_MP", "ManifoldPressure", "as the game sends it", "one per engine"),
    2: ("ENG_SHAKE_FRQ", "EngineShakeFrequency", "Hz", "one per engine"),
    3: ("ENG_SHAKE_AMP", "EngineShakeAmplitude", "0..1", "one per engine"),
    4: ("LGEARS_STATE", "GearExtension", "0..1", "one per gear leg"),
    5: ("LGEARS_PRESS", "GearPressure", "0..1", "one per gear leg"),
    6: ("EAS", "EAS", "m/s", "1"),
    7: ("AOA", "AOA", "deg (rad in the packet)", "1"),
    8: ("ACCELERATION", "Acceleration", "m/s^2 incl. gravity", "x, y, z"),
    9: ("COCKPIT_SHAKE", "CockpitShake", "Hz, 0..1", "frequency, amplitude"),
    10: ("AGL", "AGL", "m", "1"),
    11: ("FLAPS", "Flaps", "0..1", "1"),
    12: ("AIR_BRAKES", "AirBrakes", "0..1", "1"),
    13: ("AOS", "AOS", "deg (rad in the packet)", "1"),
    14: ("VERTICAL_SPEED", "VerticalSpeed", "m/s", "1"),
    15: ("TAS", "TAS", "m/s", "1"),
    16: ("IS", "InertialSpeed", "m/s (world frame)", "1"),
}
#: Indicators in radians in the packet, written in degrees (Tacview's AOA/AOS unit).
RADIANS = {7, 13}

#: id -> (spec name, event word): every event of the spec (rev 1.3).
EVENTS = {
    0: ("SET_FOCUS", "focus"), 1: ("SETUP_ENG", "setup-engine"), 2: ("SETUP_GUN", "setup-gun"),
    3: ("SETUP_LGEAR", "setup-gear"), 4: ("DROP_BOMB", "launch"), 5: ("ROCKET_LAUNCH", "launch"), 6: ("HIT", "hit"),
    7: ("DAMAGE", "damage"), 8: ("EXPLOSION", "explosion"), 9: ("GUN_FIRE", "fire"), 10: ("SRV_ADDR", "server-address"),
    11: ("SRV_TITLE", "server-title"), 12: ("SRS_ADDR", "srs-address"), 13: ("CLIENT_DAT", "client"),
    14: ("CTRL_DAT", "controlled-object"),
}


def indicator_columns(iid: int, values: tuple[float, ...]) -> dict[str, float]:
    """An indicator's values as columns: `EngineRPM` (first engine, Tacview's name), `EngineRPM2`, ...;
    `AccelerationX/Y/Z`; `CockpitShakeFrequency/Amplitude`; one-value indicators by their stem."""
    vals = [float(v) if math.isfinite(v) else math.nan for v in values]
    if iid in RADIANS:
        vals = [math.degrees(v) for v in vals]
    spec = INDICATORS.get(iid)
    stem = spec[1] if spec else f"Indicator{iid}_"
    if iid == 8:
        return {f"Acceleration{a}": v for a, v in zip("XYZ", vals)} | {f"Acceleration{i}": v for i, v in enumerate(vals[3:], 4)}
    if iid == 9:
        return dict(zip(("CockpitShakeFrequency", "CockpitShakeAmplitude"), vals)) | {
            f"CockpitShake{i}": v for i, v in enumerate(vals[2:], 3)}
    if spec and spec[3] == "1":
        return {stem: vals[0]} if len(vals) == 1 else {f"{stem}{i + 1}": v for i, v in enumerate(vals)}
    out = {f"{stem}{i + 1}": v for i, v in enumerate(vals)}
    if spec and iid == 0 and vals:
        out = {"EngineRPM": vals[0]} | {f"EngineRPM{i + 1}": v for i, v in enumerate(vals[1:], 1)}
    if iid == 4 and vals:
        out["LandingGear"] = sum(vals) / len(vals)
    return out


@dataclass
class Packet:
    tick: int
    indicators: dict[int, tuple[float, ...]] = field(default_factory=dict)
    events: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    size: int = 0


def _string(data: bytes) -> str:
    if not data:
        return ""
    n = data[0]
    return data[1:1 + n].split(b"\0", 1)[0].decode("latin-1")


def decode_event(eid: int, data: bytes) -> dict[str, Any]:
    """One event's data by the spec's structures (2-byte packing). Every event keeps its bytes as `hex` too, so a
    longer structure a later game writes loses nothing."""
    d: dict[str, Any] = {"hex": data.hex()}
    try:
        if eid in (0, 10, 11, 12):
            d["text"] = _string(data)
        elif eid == 1 and len(data) >= 20:
            d.update(zip(("index", "part_id", "local_x", "local_y", "local_z", "max_rpm"), struct.unpack_from("<hh4f", data)))
        elif eid == 2 and len(data) >= 22:
            d.update(zip(("index", "local_x", "local_y", "local_z", "projectile_mass", "muzzle_velocity"),
                         struct.unpack_from("<h5f", data)))
        elif eid == 3 and len(data) >= 16:
            d.update(zip(("index", "part_id", "local_x", "local_y", "local_z"), struct.unpack_from("<hh3f", data)))
        elif eid in (4, 5) and len(data) >= 16:
            d.update(zip(("local_x", "local_y", "local_z", "mass"), struct.unpack_from("<4f", data)))
            if len(data) >= 18:
                d["flags"] = struct.unpack_from("<H", data, 16)[0]
                d["rocket"] = 1 if (eid == 5 or d["flags"] & 1) else 0
            else:
                d["rocket"] = 1 if eid == 5 else 0
        elif eid in (6, 7) and len(data) >= 24:
            v = struct.unpack_from("<6f", data)
            d.update(zip(("local_x", "local_y", "local_z", "force_x", "force_y", "force_z"), v))
            d["force"] = math.sqrt(v[3] ** 2 + v[4] ** 2 + v[5] ** 2)
        elif eid == 8 and len(data) >= 16:
            d.update(zip(("local_x", "local_y", "local_z", "radius"), struct.unpack_from("<4f", data)))
        elif eid == 9 and data:
            d["gun"] = data[0]
        elif eid == 13 and len(data) >= 8:
            d["client_id"], d["server_client_id"] = struct.unpack_from("<ii", data)
            d["player"] = data[8:40].split(b"\0", 1)[0].decode("utf-8", "replace")
        elif eid == 14 and len(data) >= 6:
            d["parent_client_id"], d["coalition"] = struct.unpack_from("<ih", data)
    except struct.error:
        pass
    return d


def decode_telemetry(buf: bytes) -> Packet:
    """A telemetry message. Raises ValueError on anything that is not one, or is cut short."""
    if len(buf) < 12:
        raise ValueError("too short")
    pid, size, tick, ic = struct.unpack_from("<IHIB", buf, 0)
    if pid != TELEMETRY_ID:
        raise ValueError(f"packet id {pid:#x}")
    p = Packet(tick, size=size)
    off = 11
    try:
        for _ in range(ic):
            iid, n = struct.unpack_from("<HB", buf, off)
            off += 3
            p.indicators[iid] = struct.unpack_from(f"<{n}f", buf, off)
            off += 4 * n
        if off >= len(buf):
            return p  # indicators only
        ec = buf[off]
        off += 1
        for _ in range(ec):
            eid, es = struct.unpack_from("<HB", buf, off)
            off += 3
            data = buf[off:off + es]
            if len(data) < es:
                raise ValueError("event cut short")
            off += es
            p.events.append((eid, decode_event(eid, data)))
    except struct.error as e:
        raise ValueError(f"cut short: {e}") from None
    return p


MOTION_FIELDS = ("Yaw", "Pitch", "Roll", "SpinX", "SpinY", "SpinZ", "AccBodyX", "AccBodyY", "AccBodyZ")


def decode_motion(buf: bytes) -> tuple[int, dict[str, float]]:
    """A motion message: (tick, values). Angles in degrees (radians in the packet), spin in deg/s, acceleration
    m/s^2 in the body frame. Raises ValueError for anything else."""
    if len(buf) < 44:
        raise ValueError("too short")
    pid, tick = struct.unpack_from("<II", buf, 0)
    if pid != MOTION_ID:
        raise ValueError(f"packet id {pid:#x}")
    v = struct.unpack_from("<9f", buf, 8)
    out = {f"Motion{k}": (math.degrees(x) if i < 6 else x) for i, (k, x) in enumerate(zip(MOTION_FIELDS, v))}
    extra = buf[44:]
    if len(extra) >= 4:  # a longer message of a later game: every further float kept
        out |= {f"Motion{i}": x for i, x in enumerate(struct.unpack_from(f"<{len(extra) // 4}f", extra), 10)}
    return tick, out


def build_telemetry(tick: int, indicators: dict[int, list[float]], events: list[tuple[int, bytes]] = ()) -> bytes:
    """A telemetry message (tests and the docs' examples)."""
    body = struct.pack("<B", len(indicators))
    for iid, vals in indicators.items():
        body += struct.pack(f"<HB{len(vals)}f", iid, len(vals), *vals)
    body += struct.pack("<B", len(events))
    for eid, data in events:
        body += struct.pack("<HB", eid, len(data)) + data
    return struct.pack("<IHI", TELEMETRY_ID, 10 + len(body), tick) + body


def build_motion(tick: int, values: list[float]) -> bytes:
    return struct.pack("<II9f", MOTION_ID, tick, *values)
