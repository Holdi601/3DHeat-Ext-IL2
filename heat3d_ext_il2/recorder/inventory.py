"""
What IL-2's official outputs expose, item by item, and where the recorder puts each (docs/recorder.md has the same
tables for people). Built from the game's own sources, not from memory:

- the mission report's format strings, as the game's executable holds them (IL2Series.exe, Steam build of
  2026-12; one string per AType, field names and order exactly as written; AType numbers per the game's log enum),
- the telemetry and motion specs the game ships (`Doc/UDP_Output/Il2_TeleOutput.pdf` rev 1.3,
  `Il2_MotionOutput.pdf` rev 1.0),
- the ACMI writer's format strings in the same executable.

The converter records generically (every field of every line, every indicator and event id, every ACMI property),
so `observed()` below lists what a mission actually held, known or not; `coverage()` joins both.
"""

from __future__ import annotations

from .telemetry import EVENTS, INDICATORS, MOTION_FIELDS

#: AType -> the game's own format string of its fields (after `T:%i AType:%i `).
REPORT_FORMATS = {
    0: "GDate:%i.%i.%i GTime:%i:%i:%i MFile:%s MID:%s GType:%i CNTRS:%s SETTS:%s MODS:%i PRESET:%i AQMID:%i "
       "ROUNDS: %i POINTS: %i",
    1: "AMMO:%s AID:%i TID:%i",
    2: "DMG:%f AID:%i TID:%i POS(%f,%f,%f)",
    3: "AID:%i TID:%i POS(%f,%f,%f)",
    4: "PLID:%i PID:%i BUL:%i SH:%i BOMB:%i RCT:%i (%f,%f,%f)",
    5: "PID:%i POS(%f, %f, %f)",
    6: "PID:%i POS(%f, %f, %f)",
    7: "",
    8: "OBJID:%i POS(%f,%f,%f) COAL:%i TYPE:%i RES:%i ICTYPE:%i TARGETS(%s) OBJECTS(%s) PLANES(%s) MTARGETS(%s) "
       "MOBJETS(%s)",
    9: "AID:%i COUNTRY:%s POS(%f, %f, %f) IDS(%s)",
    10: "PLID:%i PID:%i BUL:%i SH:%i BOMB:%i RCT:%i (%f,%f,%f) IDS:%s LOGIN:%s NAME:%s TYPE:%s COUNTRY:%s FORM:%i "
        "FIELD:%i INAIR:%i PARENT:%i ISPL:%i ISTSTART:%i PAYLOAD:%i FUEL:%f SKIN:%s WM:%i",
    11: "GID:%i IDS:%s LID:%i",
    12: "ID:%i TYPE:%s COUNTRY:%s NAME:%s PID:%i POS(%f,%f,%f) MID:%i",
    13: "AID:%i COUNTRY:%i ENABLED:%i BC(%s)",
    14: "AID:%i BP(%s)",
    15: "VER:%i",
    16: "BOTID:%i POS(%f,%f,%f)",
    17: "ID:%i POS(%f,%f,%f)",
    18: "BOTID:%i PARENTID:%i POS(%f,%f,%f)",
    19: "",
    20: "USERID:%s USERNICKID:%s",
    21: "USERID:%s USERNICKID:%s",
}
#: Format strings the executable also holds whose AType number is not published (written generically when seen;
#: their lines carry the number themselves).
REPORT_FORMATS_UNNUMBERED = [
    "PID:%i POS(%f, %f, %f)  (a third user of this format besides takeoff and landing)",
    "OBJID:%i POS(%f,%f,%f)",
    "OBJID:%i POS(%f,%f,%f) TID:%i",
    "OBJID:%i IDS:%s",
    "TICK:%i POS(%f,%f,%f) RAD(%f)",
]

#: Where each AType goes in the .3dheat.
REPORT_PLACE = {
    0: "match.json (date, time, mission file, game type, coalitions, settings, mods, preset, rounds, points) + events",
    1: "table: `hit` on the target (Shooter, Weapon = AMMO) + Hits state",
    2: "table: `damage` on the target at POS (DMG, Shooter) + Damage/Health state",
    3: "table: `kill` (or `death` without a shooter) on the target at POS + Life state; Kills on the shooter",
    4: "table: `sortie-end` on the plane at its place (BUL, SH, BOMB, RCT left) + ammunition states",
    5: "table: `takeoff` at POS + InAir state",
    6: "table: `landing` at POS + InAir state",
    7: "events (mission end)",
    8: "objectives + table: `objective` at POS (COAL, TYPE, RES, ICTYPE, target lists)",
    9: "objectives + table: `airfield` at POS (COUNTRY, IDS); a change of COUNTRY is a state event",
    10: "units + table: `spawn` of the plane at its place (pilot, login, ammunition, fuel, payload, skin, mods, "
        "field, in air, form ...)",
    11: "units (Group, GroupLeader states of every member) + events",
    12: "units + table: `spawn` at POS (type, country, name, parent, MID)",
    13: "objectives (influence area: country, enabled, BC)",
    14: "objectives (influence area boundary points)",
    15: "match.json (log version) + events",
    16: "table: `despawn` of the bot at POS + Life/crew states",
    17: "table: `position` at POS",
    18: "table: `eject` of the bot at POS + crew states of its vehicle",
    19: "events (round end)",
    20: "events + match.json players (join)",
    21: "events + match.json players (leave)",
}

ACMI_WRITTEN = {
    "globals": ["ReferenceTime", "RecordingTime", "DataRecorder", "DataSource", "Author"],
    "object": ["T (lon|lat|alt|roll|pitch|yaw)", "AGL", "Name", "Type", "Coalition", "Color"],
    "types": ["Air+FixedWing", "Ground+Vehicle", "Ground+Vehicle+Tank", "Sea+Watercraft", "Air+Light",
              "Ground+Static+Building+Aerodrome", "Medium+Weapon+Bomb", "Medium+Weapon+Rocket", "Misc+Shrapnel",
              "Air+Parachutist", "Projectile+Shell"],
    "other": ["#<seconds> time frames", "-<id> removal"],
}

#: Asked for but not exposed by any of IL-2's official outputs: (what, why).
NOT_EXPOSED = [
    ("AI state (alert/alarm, ROE, task, detected targets, formation commands, evasive/attack mode)",
     "none of the three outputs carries an AI's state; the mission's own logic (MCUs) is not readable from outside "
     "without changing the mission or the game"),
    ("damage per part (wing, engine, tail ...) of every unit",
     "the report's DMG is a share of the whole object's strength, without the part; the telemetry's HIT/DAMAGE has "
     "the place on the own aircraft (local x/y/z, force) but no part name"),
    ("fire and smoke", "no output reports burning; a fire's damage shows only as further DMG lines (no cause given)"),
    ("crew wounds (other than killed/bailed out)", "bots' damage is reported as DMG on the bot (recorded as its "
     "Health), no wound type"),
    ("lights, radio, transponder, radar", "not in any output (WWII aircraft; IL-2 exposes none of it)"),
    ("speed, attitude rates, engine data of other units", "telemetry and motion are the own aircraft only; the ACMI "
     "has position, attitude and AGL of every unit (speed is derivable from it, written as derived only)"),
    ("captured crew", "the report has no capture state; a bailed-out bot's later removal (AType 16) is recorded"),
]

TACVIEW_VS_OURS = [
    ("every unit's position/attitude over its life", "yes (IL-2's ACMI)", "yes: the same ACMI rows, every frame "
     "kept (settable table rate), plus places of report-only units from the report"),
    ("weapons, shells, bombs, rockets, shrapnel, parachutes", "yes", "yes (same ACMI objects)"),
    ("hits, damage, kills with shooter and weapon", "no (IL-2's ACMI writes no events)",
     "yes: every AType 1/2/3 line, shooter, target, ammunition, damage share, place"),
    ("health over time", "no", "yes: Health (1 - summed DMG) and Damage on every row of the unit, each change an "
     "event with its cause"),
    ("crew state (bailed out, killed, removed) per bot and per vehicle", "no", "yes: bots as units, CrewAboard/"
     "CrewBailed/CrewKilled/CrewHit on their vehicle, change events"),
    ("takeoffs, landings, in-air state", "no", "yes (AType 5/6, INAIR)"),
    ("sortie start/end with ammunition, fuel, payload, skin, mods", "no", "yes (AType 10/4)"),
    ("groups and leaders", "no", "yes (AType 11)"),
    ("objectives, airfields (ownership), influence areas with boundaries", "no", "yes (AType 8/9/13/14)"),
    ("players joining/leaving, pilot names, logins", "pilot name only via Author", "yes (AType 10/20/21)"),
    ("own aircraft: EAS, TAS, inertial speed, AoA, AoS, vertical speed, AGL, g vector, engine RPM/manifold per "
     "engine, gear extension/pressure per leg, flaps, air brakes, shake", "no",
     "yes, at up to 50 Hz (telemetry), every sample in the `flight` table, nearest sample on the own rows"),
    ("own aircraft: hits taken with place on the airframe and force, gun fire per round per gun, bomb/rocket "
     "release with mass, explosions near it with radius", "no", "yes (telemetry events)"),
    ("own aircraft: engines, guns (projectile mass, muzzle velocity), gear legs and where they sit", "no",
     "yes (telemetry SETUP events)"),
    ("own body attitude, spin rates, body accelerations", "no", "yes (motion output, up to 50 Hz)"),
    ("server title/address, SRS address, client ids, coalition", "no", "yes (telemetry)"),
    ("chat", "no", "yes (chatlog = 1)"),
    ("the recording's own rate and the recorder's cost", "no", "yes (footer + match.json)"),
    ("every line/packet whole for later readers", "no", "yes (`raw` table)"),
]


def coverage(observed: dict | None = None) -> dict:
    """Exposed vs recorded, per route; with `observed` (what a mission held) every id/field seen is marked."""
    obs = observed or {}
    report = []
    seen_atypes = obs.get("report_atypes", {})
    for a in sorted(set(REPORT_FORMATS) | {int(k) for k in seen_atypes}):
        report.append({"atype": a, "format": REPORT_FORMATS.get(a, "(not published; fields as written)"),
                       "recorded": REPORT_PLACE.get(a, "table/events generically: every field as a Rpt_<KEY> column"),
                       "seen": seen_atypes.get(str(a), seen_atypes.get(a, {}))})
    tel = [{"id": i, "name": n, "column": c, "unit": u, "values": k, "recorded": "flight table (every sample) + "
            "own rows of the table", "seen": i in set(obs.get("indicators", []))}
           for i, (n, c, u, k) in INDICATORS.items()]
    tel += [{"id": i, "name": f"indicator_{i}", "recorded": "generically as Indicator<id>_<n>", "seen": True}
            for i in obs.get("indicators", []) if i not in INDICATORS]
    ev = [{"id": i, "name": n, "event": w, "seen": i in set(obs.get("events", []))} for i, (n, w) in EVENTS.items()]
    ev += [{"id": i, "name": f"event_{i}", "event": f"telemetry-{i}", "seen": True}
           for i in obs.get("events", []) if i not in EVENTS]
    return {
        "report": report,
        "report_unnumbered_formats": REPORT_FORMATS_UNNUMBERED,
        "telemetry_indicators": tel,
        "telemetry_events": ev,
        "motion": [{"field": f, "recorded": f"flight table Motion{f}"} for f in MOTION_FIELDS],
        "acmi": ACMI_WRITTEN | {"seen_properties": obs.get("acmi_properties", []),
                                "seen_globals": obs.get("acmi_globals", []),
                                "recorded": "every line: rows of the table (every property a column), globals in "
                                            "match.json and events, every line whole in raw"},
        "not_exposed": [{"what": w, "why": y} for w, y in NOT_EXPOSED],
        "tacview_vs_ours": [{"what": w, "tacview": t, "ours": o} for w, t, o in TACVIEW_VS_OURS],
    }
