"""The flight recorder on synthetic data only: report lines, telemetry/motion packets, the game's ACMI, startup.cfg."""

from __future__ import annotations

import io
import json
import socket
import struct
import threading
import time
import zipfile
from pathlib import Path

import pyarrow.parquet as pq
import pytest

import synth_rec as S
from heat3d_ext_il2 import cli
from heat3d_ext_il2.recorder import cfg, geo, telemetry, watch
from heat3d_ext_il2.recorder.capture import (SRC_MOTION, SRC_TELEMETRY, CaptureWriter, Listener, read_capture)
from heat3d_ext_il2.recorder.inventory import REPORT_FORMATS, coverage
from heat3d_ext_il2.recorder.merge import Options, convert
from heat3d_ext_il2.recorder.report import find_missions, parse_fields, parse_line


@pytest.fixture(autouse=True)
def _own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "appdata"))
    monkeypatch.setenv("HEAT3D_LEVELS", str(tmp_path / "no-levels"))
    monkeypatch.setenv("HEAT3D_NO_UPDATE", "1")
    monkeypatch.setattr("heat3d_ext_il2.update.startup", lambda *a, **k: None)
    monkeypatch.setattr(cfg, "running", lambda game: False)


# ------------------------------------------------------------------ the report


def test_report_fields_every_format():
    f = parse_fields(S.report_lines()[1].split("AType:0 ", 1)[1])
    assert f["GDATE"] == "1943.5.10" and f["GTIME"] == "14:30:0" and f["GTYPE"] == "0"
    assert f["MFILE"] == "Missions\\test\\synthetic.msnbin" and f["CNTRS"] == "0:0,101:1,201:2"
    assert f["ROUNDS"] == "1" and f["POINTS"] == "500" and f["MID"] == ""
    ln = parse_line(S.report_lines()[10])
    assert ln.atype == 10 and ln.get("TYPE") == "Bf 109 E-7" and ln.get("NAME") == "Test Pilot"
    assert ln.pos == pytest.approx(S.path(S.A, 50), abs=1e-3)  # the bare (x,y,z)
    assert ln.get("FUEL") == "0.500" and ln.get("SKIN") == "" and ln.get("WM") == "1"
    take = parse_line(S.report_lines()[11])
    assert take.pos == pytest.approx(S.path(S.A, 100), abs=1e-3)  # POS(x, y, z) with blanks
    bp = parse_line(S.report_lines()[3])
    assert bp.get("BP").startswith("(20000.0,0.0,20000.0)")
    af = parse_line(S.report_lines()[4])
    assert af.get("IDS") == "" and af.pos is not None
    odd = parse_line("T:5 AType:26 TICK:5 POS(1.0,2.0,3.0) RAD(150.0) NEWKEY:abc def")
    assert odd.name == "atype_26" and odd.get("RAD") == "150.0" and odd.get("NEWKEY") == "abc def"
    named = parse_line("T:5 AType:10 PLID:1 PID:2 (1.0,2.0,3.0) NAME:Hans (DE) TYPE:Ju 87 D-3")
    assert named.get("NAME") == "Hans (DE)" and named.pos == (1.0, 2.0, 3.0)
    assert parse_line("not a report line") is None


def test_inventory_covers_every_atype_and_id():
    assert set(REPORT_FORMATS) == set(range(22))
    cov = coverage({"report_atypes": {"26": {"lines": 1}}, "indicators": [0, 40], "events": [99]})
    assert any(r["atype"] == 26 for r in cov["report"])
    assert any(r["id"] == 40 for r in cov["telemetry_indicators"]) and any(r["id"] == 99 for r in cov["telemetry_events"])
    assert len(cov["telemetry_indicators"]) >= 17 and len(cov["tacview_vs_ours"]) >= 10 and cov["not_exposed"]


# ------------------------------------------------------------------ telemetry and motion


def test_telemetry_packets():
    data = telemetry.build_telemetry(77, {0: [2400.0, 2300.0], 7: [0.1], 8: [1.0, 9.8, 0.0], 4: [0.0, 1.0], 40: [5.0]},
                                     [(0, bytes([4]) + b"Yak1"), (4, struct.pack("<4fH", 1, 2, 3, 250.0, 1)),
                                      (6, struct.pack("<6f", 1, 2, 3, 3.0, 4.0, 0.0)), (9, b"\x02"),
                                      (13, struct.pack("<ii", 5, 6) + b"Pilot".ljust(32, b"\0")),
                                      (99, b"\xaa\xbb")])
    p = telemetry.decode_telemetry(data)
    assert p.tick == 77 and p.indicators[40] == (5.0,)
    cols = {}
    for i, v in p.indicators.items():
        cols |= telemetry.indicator_columns(i, v)
    assert cols["EngineRPM"] == 2400.0 and cols["EngineRPM2"] == 2300.0
    assert cols["AOA"] == pytest.approx(5.7296, abs=1e-3) and cols["AccelerationY"] == pytest.approx(9.8)
    assert cols["LandingGear"] == 0.5 and cols["Indicator40_1"] == 5.0
    ev = dict(p.events)
    assert ev[0]["text"] == "Yak1" and ev[4]["rocket"] == 1 and ev[4]["mass"] == 250.0
    assert ev[6]["force"] == pytest.approx(5.0) and ev[9]["gun"] == 2 and ev[13]["player"] == "Pilot"
    assert ev[99]["hex"] == "aabb"
    with pytest.raises(ValueError):
        telemetry.decode_telemetry(data[:20])
    tick, m = telemetry.decode_motion(telemetry.build_motion(9, [0.5, 0, 0, 1, 0, 0, 0, 0, 9.8]))
    assert tick == 9 and m["MotionYaw"] == pytest.approx(28.6479, abs=1e-3) and m["MotionAccBodyZ"] == pytest.approx(9.8)


def test_capture_file_survives_a_kill(tmp_path):
    p = tmp_path / "c.il2cap"
    w = CaptureWriter(p, {"x": 1})
    w.add(1.0, SRC_TELEMETRY, b"abc")
    w.add(2.0, SRC_MOTION, b"defg")
    w.close()
    with p.open("ab") as f:  # a record cut off mid-write
        f.write(struct.pack("<dBH", 3.0, 1, 50) + b"xx")
    c = read_capture(p)
    assert [r[2] for r in c.records] == [b"abc", b"defg"] and c.cut and c.header == {"x": 1}


def test_listener_records_datagrams_and_its_cost(tmp_path):
    lis = Listener(tmp_path / "caps", 0, 0, log=lambda s: None)
    lis.open()
    port_t, port_m = lis.bound_ports()
    th = threading.Thread(target=lis.run, daemon=True)
    th.start()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for tick in range(30):
        s.sendto(telemetry.build_telemetry(tick, {6: [100.0]}), ("127.0.0.1", port_t))
        s.sendto(telemetry.build_motion(tick, [0.0] * 9), ("127.0.0.1", port_m))
    s.sendto(b"\x01\x02", ("127.0.0.1", port_t))
    deadline = time.time() + 5
    while lis.total["datagrams"] < 61 and time.time() < deadline:
        time.sleep(0.02)
    lis.stop()
    th.join(5)
    s.close()
    c = read_capture(lis.files[0])
    srcs = [r[1] for r in c.records]
    assert srcs.count(SRC_TELEMETRY) == 30 and srcs.count(SRC_MOTION) == 30 and srcs.count(4) == 1
    cost = [n for n in c.notes() if "cost" in n][-1]["cost"]
    assert cost["datagrams"] == 61 and "cpu_share" in cost and cost["per_datagram_us"]["p99"] >= 0


# ------------------------------------------------------------------ startup.cfg


def test_install_and_remove_round_trip(tmp_path):
    game = tmp_path / "IL-2"
    (game / "data").mkdir(parents=True)
    f = game / "data" / "startup.cfg"
    f.write_bytes(S.STARTUP_CFG.replace("\n", "\r\n").encode())
    out = cfg.install(game, decimation=1)
    text = f.read_text()
    assert 'addr = "127.0.0.1:41994"' in text and 'addr1 = "127.0.0.1:41996"' in text  # the other target stays
    assert "mission_text_log = 1" in text and "tacviewrecord = 1" in text and "chatlog = 1" in text
    assert "[KEY = motiondevice]" in text and '"127.0.0.1:41997"' in text and "\r\n" in f.read_bytes().decode()
    assert (game / "data" / "startup.cfg.heat3d-recorder-backup").read_bytes() == S.STARTUP_CFG.replace("\n", "\r\n").encode()
    assert len(out) >= 6 and cfg.status(game)["ready"] and cfg.status(game)["telemetry_rate_hz"] == 50.0
    assert cfg.install(game, decimation=1)[0].endswith("already on")
    cfg.remove(game)
    assert f.read_bytes() == S.STARTUP_CFG.replace("\n", "\r\n").encode()  # exactly as before


def test_remove_leaves_what_the_user_changed_since(tmp_path):
    game = tmp_path / "IL-2"
    (game / "data").mkdir(parents=True)
    f = game / "data" / "startup.cfg"
    f.write_text(S.STARTUP_CFG)
    cfg.install(game, decimation=5, motion_port=None)
    f.write_text(f.read_text().replace("tacviewrecord = 1", "tacviewrecord = 0").replace("decimation = 5", "decimation = 3"))
    lines = cfg.remove(game)
    text = f.read_text()
    assert "tacviewrecord = 0" in text and "decimation = 3" in text and "41996" not in text
    assert "mission_text_log = 0" in text and any("changed since" in x for x in lines)


def test_install_refuses_while_the_game_runs(tmp_path, monkeypatch):
    game = tmp_path / "IL-2"
    (game / "data").mkdir(parents=True)
    (game / "data" / "startup.cfg").write_text(S.STARTUP_CFG)
    monkeypatch.setattr(cfg, "running", lambda g: True)
    assert "running" in cfg.install(game)[0]
    assert (game / "data" / "startup.cfg").read_text() == S.STARTUP_CFG


# ------------------------------------------------------------------ geo


def test_fit_and_level_frame():
    lf = geo.level_frame({"corners": {k: {"lat": a, "lon": b} for k, (a, b) in S.CORNERS.items()},
                          "heightmap": {"samples": [S.W, S.H], "cell": S.CELL, "heightMul": 1.0, "seaLevel": S.SEA},
                          "map": "m"})
    assert lf.latlon(*(lambda p: (p[0], p[2]))(S.path(S.A, 0))) == pytest.approx(S.game_to_ll(30000.0, 40000.0))
    pairs = []
    for tick in range(0, 1600, 100):
        for uid in (S.A, S.B, S.TANK):
            x, y, z = S.path(uid, tick)
            lat, lon = S.game_to_ll(x, z)
            pairs.append((x, y, z, lat, lon, y - S.SEA))
    f = geo.fit(pairs, (45, 38))
    assert f is not None and f.rms < 5.0 and f.dy == pytest.approx(-S.SEA, abs=0.01)
    assert geo.theatre_at(45.0, 38.0).id == "il2-kuban" and geo.theatre_by_map("landscape_stalin_w").id == "il2-stalingrad"


# ------------------------------------------------------------------ the whole mission


def _members(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist()}


def _table(m: dict[str, bytes], role: str):
    man = json.loads(m["manifest.json"])
    name = man["roles"][role]
    return pq.read_table(io.BytesIO(m[name])).to_pylist(), pq.read_metadata(io.BytesIO(m[name]))


def test_convert_merges_all_three(tmp_path):
    reports = S.write_report(tmp_path / "logs")
    acmi = S.write_acmi(tmp_path / "Tracks" / "t.acmi")
    cap = S.write_capture(tmp_path / "caps" / "a.il2cap")
    out = tmp_path / "out"
    path = convert(find_missions(reports)[0], acmi, [cap], out, Options())
    assert path.parent == out / "il2" / "Kuban"
    assert path.name == "Kuban_Single_Single-Player_2026-12-20-14-30-00.3dheat"
    m = _members(path)
    man = json.loads(m["manifest.json"])
    assert {"table", "match", "flight", "units", "objectives", "events", "raw", "coverage"} <= set(man["roles"])
    rows, md = _table(m, "table")
    meta = md.metadata
    hint = json.loads(meta[b"heat3d"])
    foot = json.loads(meta[b"acmi"])
    verdict = json.loads(meta[b"heat3d_check"])  # is the recording whole?
    assert verdict["game"] == "il2" and {c["id"]: c["ok"] for c in verdict["checks"]}["people"] is True
    assert hint["geo"] == {"lat0": 45.0, "lon0": 38.0, "projection": "tangent-plane", "east": "X", "north": "Y",
                           "up": "Altitude"}
    assert foot["frame"]["name"] == "acmi-fit" and foot["frame"]["rms_m"] < 10.0
    assert foot["rates"]["telemetry_hz"] == pytest.approx(10.0) and foot["rates"]["acmi_frames_per_s_per_unit"] == 5.0
    events = {r["Event"] for r in rows}
    assert {"spawn", "takeoff", "hit", "damage", "kill", "eject", "despawn", "landing", "sortie-end", "state",
            "position", "fire", "atype_26", "airfield"} <= events
    b = str(S.B)
    kill = next(r for r in rows if r["Event"] == "kill")
    assert kill["Object"] == b and kill["Shooter"] == str(S.A) and kill["Rpt_AID"] == S.A
    # the place of the kill from the report's POS, through the fit, lands on the ACMI track of B
    track = [r for r in rows if r["Object"] == b and r["Event"] == "" and abs(r["Time"] - kill["Time"]) < 0.25]
    assert track and abs(track[0]["X"] - kill["X"]) < 30 and abs(track[0]["Y"] - kill["Y"]) < 30
    # states on every row: B's health after 0.3 + 0.25 damage, its pilot bailed out
    late = [r for r in rows if r["Object"] == b and r["Event"] == "" and r["Time"] > kill["Time"] - 0.5]
    assert late and late[-1]["Health"] == pytest.approx(0.45) and late[-1]["Hits"] == 1
    gone = next(r for r in rows if r["Object"] == b and r["Event"] == "despawn")
    assert gone["CrewBailed"] == 1 and gone["CrewAboard"] == 0 and gone["Life"] == "destroyed"
    assert any(r["Event"] == "state" and r["StateColumn"] == "Life" and "destroyed" in r["Detail"] for r in rows)
    hit = next(r for r in rows if r["Event"] == "hit" and r["Object"] == b)
    assert hit["Weapon"] == "BULLET_GER_7-92x57_AP"
    # the own aircraft: telemetry columns on its rows, its events at its place
    own = [r for r in rows if r["Object"] == str(S.A) and r["Event"] == "" and r.get("EAS") == r.get("EAS")]
    assert own and own[0]["EngineRPM"] >= 2300 and own[0]["Pilot"] == "Test Pilot"
    tel_hit = next(r for r in rows if r["Event"] == "hit" and r.get("TelemetryEvent") == "HIT")
    assert tel_hit["Object"] == str(S.A) and tel_hit["Tel_Force"] == pytest.approx(1500.0)
    shells = [r for r in rows if r.get("Type") == "Projectile+Shell"]
    assert shells and shells[0]["Name"] == "BULLET_GER_7-92x57_AP"
    flight, _ = _table(m, "flight")
    assert len(flight) == 321 and "MotionYaw" in flight[0] and "Indicator40_1" in flight[0] and "TAS" in flight[0]
    units, _ = _table(m, "units")
    ub = next(u for u in units if u["Object"] == b)
    assert ub["End"] == "destroyed" and ub["InAcmi"] == 1 and ub["Rpt_MID"] == "7"
    objectives, _ = _table(m, "objectives")
    assert {o["Kind"] for o in objectives} >= {"airfield", "influence-area", "influence-boundary", "atype_26"}
    raw, _ = _table(m, "raw")
    assert sum(1 for r in raw if r["file"].startswith("missionReport")) == len(S.report_lines())
    assert any(r["file"] == "telemetry" for r in raw) and any(r["file"] == "t.acmi" for r in raw)
    doc = json.loads(m[man["roles"]["match"]])
    assert doc["format"] == "heat3d-sim-recording" and doc["own_object"] == str(S.A)
    assert doc["alignment"]["acmi"]["by"].startswith("units") and doc["alignment"]["telemetry"][0]["by"] == "report tick"
    assert doc["ids"]["in_both"] == 3 and doc["ids"]["same_name_in_both"] == 3
    assert doc["recorder_cost"]["summary"]["cpu_share_mean"] < 0.01
    assert 26 in doc["coverage"]["report_atypes_seen"] and 99 in doc["coverage"]["telemetry_events_seen"]


def test_a_shell_past_the_tank_is_a_near_miss(tmp_path):
    acmi = S.write_acmi(tmp_path / "Tracks" / "t.acmi", past=4.0)
    rep = find_missions(S.write_report(tmp_path / "logs"))[0]
    m = _members(convert(rep, acmi, [], tmp_path / "out", Options()))
    rows, _ = _table(m, "table")
    (r,) = [r for r in rows if r["Event"] == "nearmiss"]
    assert r["Object"] == str(S.TANK) and r["Name"] == "T-34" and r["WeaponName"] == "SHELL_X" and r["Inferred"] == "inferred"
    # 4 m east of a tank heading north-east (45 degrees): off its flank by its own box.
    assert r["missKind"] == "beside" and 0.3 < r["missDistance"] < 2.4 and 1 < r["missRight"] < 3
    assert r["missCalc"] == 0 and r["burst"] == 1 and r["fromX"] == r["fromX"]
    man = json.loads(m["manifest.json"])
    aim = json.loads(m[man["roles"]["match"]])["selfCheck"]["aim"]
    assert aim["nearMisses"] == 1 and aim["shots"] >= 2
    # A unit the report says was hit at that moment was hit, not missed.
    rep.pieces[0].write_text(rep.pieces[0].read_text(encoding="utf-8") + f"T:235 AType:1 AMMO:SHELL_X AID:{S.A} TID:{S.TANK}\n", encoding="utf-8")
    rows, _ = _table(_members(convert(find_missions(rep.pieces)[0], acmi, [], tmp_path / "out2", Options())), "table")
    assert not any(r["Event"] == "nearmiss" for r in rows)


def test_table_rate_thins_positions_not_events(tmp_path):
    reports = S.write_report(tmp_path / "logs")
    acmi = S.write_acmi(tmp_path / "Tracks" / "t.acmi")
    full = convert(find_missions(reports)[0], acmi, [], tmp_path / "a", Options())
    thin = convert(find_missions(reports)[0], acmi, [], tmp_path / "b", Options(table_rate=1.0))
    rf, _ = _table(_members(full), "table")
    rt, _ = _table(_members(thin), "table")
    pos = lambda rows: sum(1 for r in rows if r["Event"] == "" and r["Object"] == str(S.TANK))  # noqa: E731
    assert pos(rt) < pos(rf) / 3
    assert sorted(r["Event"] for r in rf if r["Event"]) == sorted(r["Event"] for r in rt if r["Event"])


def test_report_alone_with_a_level_json(tmp_path, monkeypatch):
    reports = S.write_report(tmp_path / "logs")
    levels = tmp_path / "levels"
    S.write_level(levels)
    path = convert(find_missions(reports)[0], None, [], tmp_path / "out",
                   Options(level_dirs=[levels], map_hint="landscape_test_w"))
    rows, md = _table(_members(path), "table")
    assert json.loads(md.metadata[b"acmi"])["frame"]["name"] == "level-corners"
    kill = next(r for r in rows if r["Event"] == "kill")
    lat, lon = S.game_to_ll(S.path(S.B, 1100)[0], S.path(S.B, 1100)[2])
    assert kill["Latitude"] == pytest.approx(lat, abs=1e-6) and kill["Longitude"] == pytest.approx(lon, abs=1e-6)
    assert kill["Altitude"] == pytest.approx(900.0 - S.SEA)


def test_report_alone_without_a_map_keeps_game_metres(tmp_path):
    reports = S.write_report(tmp_path / "logs")
    path = convert(find_missions(reports)[0], None, [], tmp_path / "out", Options())
    rows, md = _table(_members(path), "table")
    assert "geo" not in json.loads(md.metadata[b"heat3d"])
    kill = next(r for r in rows if r["Event"] == "kill")
    assert kill["X"] == pytest.approx(S.path(S.B, 1100)[2]) and kill["Y"] == pytest.approx(S.path(S.B, 1100)[0])
    assert path.parent.name == "unknown-map"


def test_watch_converts_a_finished_mission_once(tmp_path, monkeypatch):
    game = tmp_path / "IL-2"
    (game / "data").mkdir(parents=True)
    (game / "data" / "startup.cfg").write_text(S.STARTUP_CFG)
    S.write_report(game / "data" / "logs" / "txt")
    S.write_acmi(game / "data" / "Tracks" / "mission.acmi")
    caps = tmp_path / "caps"
    S.write_capture(caps / "a.il2cap")
    out = tmp_path / "out"
    now = time.time() + 3600
    got = watch.run_once([game], out, caps, Options(), settle_s=60, log=lambda s: None, now=now)
    assert len(got) == 1 and got[0].suffix == ".3dheat"
    doc = json.loads(next(v for k, v in _members(got[0]).items() if k.endswith(".match.json")))
    assert doc["sources"]["acmi"] == "mission.acmi" and doc["sources"]["captures"] == ["a.il2cap"]
    assert watch.run_once([game], out, caps, Options(), settle_s=60, log=lambda s: None, now=now) == []
    # still being written: not converted
    S.write_report(game / "data" / "logs" / "txt2")
    assert watch.run_once([game], out, caps, Options(), settle_s=60, log=lambda s: None, now=time.time()) == []


def test_cli_recorder_commands(tmp_path, capsys):
    game = tmp_path / "IL-2"
    (game / "data").mkdir(parents=True)
    (game / "data" / "startup.cfg").write_text(S.STARTUP_CFG)
    assert cli.main(["recorder", "inventory", "--json"]) == 0
    assert "telemetry_indicators" in capsys.readouterr().out
    assert cli.main(["recorder", "install", "--game", str(game), "--rate", "10", "--dry-run"]) == 0
    assert "decimation: 2 -> 5" in capsys.readouterr().out and "41996" not in (game / "data" / "startup.cfg").read_text()
    assert cli.main(["recorder", "status", "--game", str(game)]) == 0
    assert "not set up" in capsys.readouterr().out
    S.write_report(game / "data" / "logs" / "txt")
    assert cli.main(["recorder", "convert", "--game", str(game), "-o", str(tmp_path / "out")]) == 0
    assert any(x.startswith("ok ") and x.endswith(".3dheat") for x in capsys.readouterr().out.splitlines())


# ------------------------------------------------------------------ Tacview and the game's own recording keep working


def _fingerprint(folder: Path) -> dict[str, tuple[str, int, int]]:
    import hashlib

    return {p.name: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(folder.iterdir()) if p.is_file()}


def test_game_recordings_and_reports_are_only_read(tmp_path):
    game = tmp_path / "IL-2"
    (game / "data").mkdir(parents=True)
    (game / "data" / "startup.cfg").write_text(S.STARTUP_CFG)
    logs, tracks = game / "data" / "logs" / "txt", game / "data" / "Tracks"
    S.write_report(logs)
    S.write_acmi(tracks / "mission.acmi")
    S.write_acmi(tracks / "other.acmi", delay=7200.0)  # one no report claims: converted on its own
    before = (_fingerprint(tracks), _fingerprint(logs))
    caps = tmp_path / "caps"
    S.write_capture(caps / "a.il2cap")
    now = time.time() + 3600
    assert watch.run_once([game], tmp_path / "w", caps, Options(), settle_s=60, log=lambda s: None, now=now)
    assert cli.main(["recorder", "convert", "--game", str(game), "-o", str(tmp_path / "c")]) == 0
    convert(find_missions(sorted(logs.iterdir()))[0], tracks / "mission.acmi", [], tmp_path / "d", Options())
    assert (_fingerprint(tracks), _fingerprint(logs)) == before  # same files, bytes and times
    for p in list(tracks.iterdir()) + list(logs.iterdir()):  # not held open: Windows would refuse the rename
        moved = p.with_name(p.name + ".x")
        p.rename(moved)
        moved.rename(p)


def test_install_and_remove_keep_other_targets(tmp_path):
    original = (
        "[KEY = system]\r\n\tmission_text_log = 0\r\n[END]\r\n"
        "[KEY = telemetrydevice]\r\n"
        "\taddr = \"127.0.0.1\"\r\n"  # the game's default target (port from `port`)
        "\taddr1 = \"127.0.0.1:41994\"   // JoyPro\r\n"
        "\taddr2 = \"192.168.1.20:4123\"\r\n"
        "\tdecimation = 2\r\n\tenable = true\r\n\tport = 4322\r\n[END]\r\n"
        "[KEY = motiondevice]\r\n\taddr = \"127.0.0.1:4321\"\r\n\tdecimation = 1\r\n\tenable = true\r\n"
        "\tport = 4321\r\n[END]\r\n"
        "[KEY = track_record]\r\n\ttacviewrecord = 1\r\n[END]\r\n"
    )
    game = tmp_path / "IL-2"
    (game / "data").mkdir(parents=True)
    f = game / "data" / "startup.cfg"
    f.write_bytes(original.encode())
    theirs = [line for line in original.split("\r\n") if line.strip().startswith("addr")]
    cfg.install(game, decimation=1)
    installed = f.read_bytes().decode().split("\r\n")
    for line in theirs:  # every other target still there, byte for byte
        assert installed.count(line) == 1
    assert '\taddr3 = "127.0.0.1:41996"' in installed and '\taddr1 = "127.0.0.1:41997"' in installed
    assert "\ttacviewrecord = 1" in installed  # the game's own Tacview recording stays on
    cfg.remove(game)
    assert f.read_bytes() == original.encode()
