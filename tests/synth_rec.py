"""A synthetic IL-2 mission for the recorder's tests: report pieces, the game's ACMI, a capture of telemetry and
motion, a level JSON. Nothing of the game in it: numbers made up, formats as the game's format strings and specs."""

from __future__ import annotations

import json
import math
import struct
from datetime import datetime, timezone
from pathlib import Path

from heat3d_ext_il2.recorder.capture import SRC_MOTION, SRC_TELEMETRY, CaptureWriter
from heat3d_ext_il2.recorder.telemetry import build_motion, build_telemetry

STAMP = "2026-12-20_14-30-00"
#: A 100 x 80 km map in the Kuban theatre box.
CORNERS = {"MapNW": (45.40, 37.50), "MapNE": (45.40, 38.78), "MapSE": (44.68, 38.78), "MapSW": (44.68, 37.50)}
CELL, W, H = 50.0, 2001, 1601  # (W-1)*cell = 100 km east-west, (H-1)*cell = 80 km north-south
SEA = 100.0

A, A_BOT = 1773568, 1774592  # the player's plane and its pilot
B, B_BOT = 1777664, 1778688  # an AI plane and its pilot
TANK = 1781760
DUR_T = 1600  # ticks


def game_to_ll(x: float, z: float) -> tuple[float, float]:
    u, v = z / ((W - 1) * CELL), ((H - 1) * CELL - x) / ((H - 1) * CELL)
    nw, ne, se, sw = (CORNERS[k] for k in ("MapNW", "MapNE", "MapSE", "MapSW"))
    top = (nw[0] + (ne[0] - nw[0]) * u, nw[1] + (ne[1] - nw[1]) * u)
    bot = (sw[0] + (se[0] - sw[0]) * u, sw[1] + (se[1] - sw[1]) * u)
    return top[0] + (bot[0] - top[0]) * v, top[1] + (bot[1] - top[1]) * v


def path(uid: int, tick: float) -> tuple[float, float, float]:
    """Game metres (x north, y height, z east) of each unit at a tick."""
    s = tick / 50.0
    if uid == A:
        return 30000.0 + 60.0 * s, 600.0 + 2.0 * s, 40000.0 + 20.0 * s
    if uid == B:
        return 34000.0 - 50.0 * s, 900.0, 41000.0 + 30.0 * s
    return 20000.0 + 2.0 * s, 150.0, 30000.0  # the tank


def _p(xyz) -> str:
    return f"POS({xyz[0]:.3f},{xyz[1]:.3f},{xyz[2]:.3f})"


def report_lines() -> list[str]:
    L = [
        "T:0 AType:15 VER:17",
        "T:0 AType:0 GDate:1943.5.10 GTime:14:30:0 MFile:Missions\\test\\synthetic.msnbin MID: GType:0 "
        "CNTRS:0:0,101:1,201:2 SETTS:00000000010000000000 MODS:0 PRESET:0 AQMID:0 ROUNDS: 1 POINTS: 500",
        "T:0 AType:13 AID:16384 COUNTRY:201 ENABLED:1 BC(0,0,0)",
        "T:1 AType:14 AID:16384 BP((20000.0,0.0,20000.0),(40000.0,0.0,20000.0),(40000.0,0.0,60000.0))",
        f"T:1 AType:9 AID:20480 COUNTRY:201 POS(30000.000, 600.000, 40000.000) IDS()",
        f"T:50 AType:12 ID:{B} TYPE:Yak-1 ser.69 COUNTRY:101 NAME:Plane PID:-1 {_p(path(B, 50))} MID:7",
        f"T:50 AType:12 ID:{B_BOT} TYPE:BotPilot_Yak1 COUNTRY:101 NAME:BotPilot_Yak1 PID:{B} {_p(path(B, 50))} MID:7",
        f"T:50 AType:12 ID:{TANK} TYPE:T-34 COUNTRY:101 NAME:Vehicle PID:-1 {_p(path(TANK, 50))} MID:8",
        f"T:50 AType:12 ID:{A_BOT} TYPE:BotPilot_Bf109 COUNTRY:201 NAME:BotPilot_Bf109 PID:{A} {_p(path(A, 50))} MID:9",
        "T:50 AType:11 GID:115711 IDS:1777664 LID:1777664",
        f"T:50 AType:10 PLID:{A_BOT} PID:{A} BUL:1000 SH:0 BOMB:0 RCT:0 ({path(A, 50)[0]:.3f},{path(A, 50)[1]:.3f},"
        f"{path(A, 50)[2]:.3f}) IDS:00000000-0000-0000-0000-000000000000 LOGIN:00000000-0000-0000-0000-000000000001 "
        "NAME:Test Pilot TYPE:Bf 109 E-7 COUNTRY:201 FORM:0 FIELD:0 INAIR:1 PARENT:-1 ISPL:1 ISTSTART:1 PAYLOAD:0 "
        "FUEL:0.500 SKIN: WM:1",
        f"T:100 AType:5 PID:{A} POS({path(A, 100)[0]:.3f}, {path(A, 100)[1]:.3f}, {path(A, 100)[2]:.3f})",
        f"T:200 AType:17 ID:{TANK} {_p(path(TANK, 200))}",
        f"T:1000 AType:1 AMMO:BULLET_GER_7-92x57_AP AID:{A} TID:{B}",
        f"T:1000 AType:2 DMG:0.300 AID:{A} TID:{B} {_p(path(B, 1000))}",
        f"T:1001 AType:1 AMMO:BULLET_GER_7-92x57_AP AID:{A} TID:{B_BOT}",
        f"T:1001 AType:2 DMG:0.500 AID:{A} TID:{B_BOT} {_p(path(B, 1001))}",
        f"T:1050 AType:2 DMG:0.250 AID:{A} TID:{B} {_p(path(B, 1050))}",
        f"T:1100 AType:18 BOTID:{B_BOT} PARENTID:{B} {_p(path(B, 1100))}",
        f"T:1100 AType:3 AID:{A} TID:{B} {_p(path(B, 1100))}",
        f"T:1200 AType:16 BOTID:{B_BOT} {_p(path(B, 1100))}",
        f"T:1300 AType:26 TICK:1300 {_p(path(TANK, 1300))} RAD(150.0)",
        f"T:1500 AType:6 PID:{A} POS({path(A, 1500)[0]:.3f}, {path(A, 1500)[1]:.3f}, {path(A, 1500)[2]:.3f})",
        f"T:1550 AType:4 PLID:{A_BOT} PID:{A} BUL:640 SH:0 BOMB:0 RCT:0 ({path(A, 1550)[0]:.3f},"
        f"{path(A, 1550)[1]:.3f},{path(A, 1550)[2]:.3f})",
        "T:1551 AType:16 BOTID:1774592 POS(0.000,0.000,0.000)",
        "T:1600 AType:7",
    ]
    return L


def write_report(folder: Path, pieces: int = 2) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    lines = report_lines()
    cut = len(lines) // pieces
    out = []
    for n in range(pieces):
        part = lines[n * cut:(n + 1) * cut if n < pieces - 1 else None]
        p = folder / f"missionReport({STAMP})[{n}].txt"
        p.write_text("\n".join(part) + "\n", encoding="utf-8")
        out.append(p)
    return out


def started() -> float:
    return datetime.strptime(STAMP, "%Y-%m-%d_%H-%M-%S").timestamp()


def write_acmi(path_: Path, delay: float = 0.5, past: float | None = None) -> Path:
    """The game's ACMI: starts `delay` s after the report (RecordingTime says so), frames every 0.2 s. `past`: an Axis shell flies
    north from t 4 to 5.4 s, so many metres east of the tank, 2 m over its foot."""
    t0 = started() + delay
    rec = datetime.fromtimestamp(t0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    L = ["FileType=text/acmi/tacview", "FileVersion=2.1", "0,ReferenceTime=1943-05-10T14:30:00Z",
         f"0,RecordingTime={rec}", "0,DataRecorder=IL-2 Sturmovik", "0,DataSource=IL-2 Sturmovik",
         "0,Author=Test Pilot"]
    names = {A: ("Bf 109 E-7", "Air+FixedWing", "Axis", "Blue"), B: ("Yak-1 ser.69", "Air+FixedWing", "Allies", "Red"),
             TANK: ("T-34", "Ground+Vehicle+Tank", "Allies", "Red")}
    born: set[int] = set()
    shell = 0x9000001
    t = 0.0
    while t <= DUR_T / 50.0 - delay:
        L.append(f"#{t:.2f}")
        tick = (t + delay) * 50.0
        for uid, (nm, ty, co, col) in names.items():
            if uid == B and tick > 1100:
                if uid in born:
                    L.append(f"-{uid:x}")
                    born.discard(uid)
                continue
            if tick < 50:
                continue
            x, y, z = path(uid, tick)
            lat, lon = game_to_ll(x, z)
            alt = y - SEA
            if uid not in born:
                born.add(uid)
                L.append(f"{uid:x},T={lon:.9f}|{lat:.9f}|{alt:.9f}|0.0|0.0|{45.0:.1f},AGL={alt - 50:.2f},"
                         f"Name={nm},Type={ty},Coalition={co},Color={col}")
            else:
                L.append(f"{uid:x},T={lon:.9f}|{lat:.9f}|{alt:.9f}|1.0|2.0|45.0")
                L.append(f"{uid:x},AGL={alt - 50:.2f}")
        if abs(tick - 1000) < 6:
            x, y, z = path(A, tick)
            lat, lon = game_to_ll(x, z)
            L.append(f"{shell:x},T={lon:.9f}|{lat:.9f}|{y - SEA:.9f},Type=Projectile+Shell,Name=BULLET_GER_7-92x57_AP")
            shell += 1
        if past is not None and 3.95 < t < 5.45:
            x, y, z = path(TANK, 235)  # at t 4.2 s
            lat, lon = game_to_ll(x + 400.0 * (t - 4.2), z + past)
            L.append(f"9100001,T={lon:.9f}|{lat:.9f}|{y + 2 - SEA:.9f}" + (",Type=Projectile+Shell,Name=SHELL_X,Coalition=Axis" if t < 4.1 else ""))
        if past is not None and abs(t - 5.6) < 0.05:
            L.append("-9100001")
        t = round(t + 0.2, 6)
    path_.parent.mkdir(parents=True, exist_ok=True)
    path_.write_text("\n".join(L) + "\n", encoding="utf-8")
    return path_


def write_capture(path_: Path, every: int = 5) -> Path:
    """Telemetry + motion at 50 Hz / `every`, ticks on the report's clock, a little arrival jitter."""
    w = CaptureWriter(path_, {"started": started(), "utc_offset_s": 0.0, "decimation": str(every)})
    for tick in range(0, DUR_T + 1, every):
        arrival = started() + tick / 50.0 + 0.004 + 0.003 * math.sin(tick)
        ev = []
        if tick == 50:
            ev.append((0, bytes([10]) + b"Bf 109 E-7"))
            ev.append((1, struct.pack("<hh4f", 0, 7, 0.0, 0.0, 2.5, 2400.0)))
            ev.append((2, struct.pack("<h5f", 0, 0.5, 0.2, 1.0, 0.0118, 760.0)))
            ev.append((3, struct.pack("<hh3f", 0, 1, -1.0, -1.2, 0.5)))
            ev.append((14, struct.pack("<ih", -1, 2)))
        if 995 <= tick <= 1005:
            ev.append((9, bytes([0])))
        if tick == 1200:
            ev.append((6, struct.pack("<6f", 1.0, 0.2, -3.0, 0.0, 0.0, 1500.0)))
            ev.append((7, struct.pack("<6f", 1.0, 0.2, -3.0, 0.0, 0.0, 1500.0)))
            ev.append((99, b"\x01\x02"))
        ind = {0: [2300.0 + tick % 7], 1: [1.2], 4: [0.0, 0.0, 1.0], 6: [100.0 + tick / 50.0], 7: [0.05],
               8: [0.0, 9.81, 0.5], 10: [500.0], 14: [2.0], 15: [105.0], 16: [104.0], 40: [7.0, 8.0]}
        w.add(arrival, SRC_TELEMETRY, build_telemetry(tick, ind, ev))
        w.add(arrival + 0.001, SRC_MOTION, build_motion(tick, [0.1, 0.02, -0.05, 0.0, 0.01, 0.0, 0.1, 0.2, 9.8]))
    w.note({"cost": {"wall_s": 32.0, "cpu_s": 0.05, "cpu_share": 0.0016, "datagrams": 640, "bytes": 90000,
                     "rate_hz": 20.0, "per_datagram_us": {"p50": 4.0, "p99": 20.0, "max": 80.0}}, "final": True})
    w.close()
    return path_


def write_level(levels: Path) -> Path:
    d = levels / "il2" / "landscape_test_s"
    d.mkdir(parents=True, exist_ok=True)
    doc = {"format": "heat3d-il2-level", "map": "landscape_test_s",
           "heightmap": {"samples": [W, H], "cell": CELL, "heightMul": 1.0, "seaLevel": SEA},
           "corners": {k: {"lat": v[0], "lon": v[1]} for k, v in CORNERS.items()},
           "seasons": ["landscape_test_s", "landscape_test_w"]}
    p = d / "landscape_test_s.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


STARTUP_CFG = """[KEY = system]
\tmission_text_log = 0
\ttext_log_folder = "logs\\\\txt\\\\"
[END]
[KEY = telemetrydevice]
\taddr = "127.0.0.1:41994"
\tdecimation = 2
\tenable = true
\tport = 4322
[END]
[KEY = track_record]
\ttacviewrecord = 0
[END]
"""
