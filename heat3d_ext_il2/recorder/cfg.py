"""
Switching the game's outputs on (`recorder install`) and back (`recorder remove`), in `<game>/data/startup.cfg`.

Only logging and telemetry keys are added or enabled; nothing else in the file changes, other telemetry targets
(a motion rig, JoyPro, SimHub ...) stay as they are:

    [KEY = system]           mission_text_log = 1, chatlog = 1          (mission reports, chat log)
    [KEY = track_record]     tacviewrecord = 1                          (the game's own Tacview recording)
    [KEY = telemetrydevice]  addrN = "127.0.0.1:41996", enable = true, decimation = <rate>
    [KEY = motiondevice]     addrN = "127.0.0.1:41997", enable = true, decimation = <rate>

`decimation` is the output's rate: 50 Hz / decimation (1 = 50 Hz, the most the game sends). It is one setting per
output, so another program reading the same output gets the same rate.

Before the first change the file is copied to `startup.cfg.heat3d-recorder-backup` (once). Every change is noted
(old and new value) in the recorder's own data folder; `remove` undoes exactly those changes whose value is still
ours, so a setting the user changed since is left alone. Neither runs while the game runs (the game writes the
file when it closes).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from ..app import paths

BACKUP = ".heat3d-recorder-backup"
SECTION = re.compile(r"^\s*\[KEY\s*=\s*([^\]\s]+)\s*\]\s*$", re.I)
END = re.compile(r"^\s*\[END\]\s*$", re.I)
KEYVAL = re.compile(r"^(\s*)([A-Za-z0-9_]+)\s*=\s*(.*?)\s*$")
EXES = ("Il-2.exe", "IL2Series.exe", "DServer.exe")
FOLDERS = ("IL-2 Sturmovik Battle of Stalingrad", "IL-2 Sturmovik Great Battles", "IL2Series")


def value(v: str) -> str:
    return v.split("//", 1)[0].strip().strip('"').strip()


@dataclass
class Change:
    section: str
    key: str
    old: str | None  # None: the line was added
    new: str
    section_added: bool = False

    def text(self) -> str:
        if self.section_added:
            return f"add [KEY = {self.section}] {self.key} = {self.new}"
        return f"[KEY = {self.section}] {self.key}: {'(new)' if self.old is None else self.old} -> {self.new}"


class Cfg:
    def __init__(self, text: str):
        self.nl = "\r\n" if "\r\n" in text else "\n"
        self.lines = text.splitlines()

    def text(self) -> str:
        return self.nl.join(self.lines) + self.nl

    def section(self, name: str) -> tuple[int, int] | None:
        for i, line in enumerate(self.lines):
            m = SECTION.match(line)
            if m and m.group(1).lower() == name.lower():
                for j in range(i + 1, len(self.lines)):
                    if END.match(self.lines[j]):
                        return i, j
                return None
        return None

    def items(self, name: str) -> list[tuple[int, str, str, str]]:
        """(line index, indent, key, value) of a section."""
        s = self.section(name)
        if s is None:
            return []
        out = []
        for i in range(s[0] + 1, s[1]):
            m = KEYVAL.match(self.lines[i])
            if m:
                out.append((i, m.group(1) or "\t", m.group(2), value(m.group(3))))
        return out

    def get(self, name: str, key: str) -> str | None:
        return next((v for _i, _ind, k, v in self.items(name) if k.lower() == key.lower()), None)

    def set(self, name: str, key: str, new: str, quoted: bool = False) -> Change | None:
        shown = f'"{new}"' if quoted else new
        s = self.section(name)
        if s is None:
            while self.lines and not self.lines[-1].strip():
                self.lines.pop()
            self.lines += [f"[KEY = {name}]", f"\t{key} = {shown}", "[END]"]
            return Change(name, key, None, new, section_added=True)
        items = self.items(name)
        indent = items[-1][1] if items else "\t"
        for i, ind, k, v in items:
            if k.lower() == key.lower():
                if v == new:
                    return None
                self.lines[i] = f"{ind}{k} = {shown}"
                return Change(name, k, v, new)
        self.lines.insert(s[1], f"{indent}{key} = {shown}")
        return Change(name, key, None, new)

    def remove_key(self, name: str, key: str) -> None:
        for i, _ind, k, _v in self.items(name):
            if k.lower() == key.lower():
                del self.lines[i]
                return

    def remove_section(self, name: str) -> None:
        s = self.section(name)
        if s:
            del self.lines[s[0]:s[1] + 1]


def _target_change(c: Cfg, section: str, target: str, decimation: int | None, port_default: int) -> list[Change]:
    """One more target for an output section (`addrN`), the output on, its rate."""
    out: list[Change] = []
    items = c.items(section)
    addrs = {k.lower(): v for _i, _ind, k, v in items if k.lower().startswith("addr")}
    if c.section(section) is None:
        out.append(c.set(section, "addr", target, quoted=True))
        out[-1].section_added = True
        for k, v in (("decimation", str(decimation or 1)), ("enable", "true"), ("port", str(port_default))):
            ch = c.set(section, k, v)
            ch.section_added = True
            out.append(ch)
        return out
    if target not in addrs.values():
        free = "addr" if "addr" not in addrs else next(f"addr{n}" for n in range(1, 100) if f"addr{n}" not in addrs)
        out.append(c.set(section, free, target, quoted=True))
    if (c.get(section, "enable") or "").lower() not in ("true", "1"):
        out.append(c.set(section, "enable", "true"))
    if decimation:
        ch = c.set(section, "decimation", str(decimation))
        if ch:
            out.append(ch)
    return [x for x in out if x]


def plan(text: str, *, decimation: int = 1, telemetry_port: int = 41996, motion_port: int | None = 41997,
         chat: bool = True) -> tuple[str, list[Change]]:
    """The file with the recorder's keys on, and the changes."""
    c = Cfg(text)
    changes: list[Change] = []
    for section, key, v in (("system", "mission_text_log", "1"), ("track_record", "tacviewrecord", "1")):
        ch = c.set(section, key, v)
        if ch:
            changes.append(ch)
    if chat:
        ch = c.set("system", "chatlog", "1")
        if ch:
            changes.append(ch)
    changes += _target_change(c, "telemetrydevice", f"127.0.0.1:{telemetry_port}", decimation, 4322)
    if motion_port:
        changes += _target_change(c, "motiondevice", f"127.0.0.1:{motion_port}", decimation, 4321)
    return c.text(), changes


def undo(text: str, changes: list[dict]) -> tuple[str, list[str]]:
    """The file with the noted changes taken back where their value is still the recorder's."""
    c = Cfg(text)
    done: list[str] = []
    added_sections = {ch["section"] for ch in changes if ch.get("section_added")}
    for ch in reversed(changes):
        sec, key, old, new = ch["section"], ch["key"], ch.get("old"), ch["new"]
        if sec in added_sections:
            continue
        cur = c.get(sec, key)
        if cur != new:
            done.append(f"leave [KEY = {sec}] {key} = {cur} (changed since)")
            continue
        if old is None:
            c.remove_key(sec, key)
            done.append(f"remove [KEY = {sec}] {key}")
        else:
            quoted = key.lower().startswith("addr")
            c.set(sec, key, old, quoted=quoted)
            done.append(f"[KEY = {sec}] {key} back to {old}")
    for sec in added_sections:
        mine = [ch for ch in changes if ch["section"] == sec]
        if all(c.get(sec, ch["key"]) == ch["new"] for ch in mine) and len(c.items(sec)) == len(mine):
            c.remove_section(sec)
            done.append(f"remove [KEY = {sec}]")
        else:
            done.append(f"leave [KEY = {sec}] (changed since)")
    return c.text(), done


# ------------------------------------------------------------------ installs


def installs(given: list[str] | None = None) -> list[Path]:
    """IL-2 folders with a data/startup.cfg: the ones given, else Steam's and the launcher's usual folders."""
    from ..install import _launcher_folders, steam_libraries

    cands = [Path(g) for g in given or []]
    if not cands:
        cands = [lib / "steamapps" / "common" / f for lib in steam_libraries() for f in FOLDERS] + _launcher_folders()
    out = []
    for c in cands:
        try:
            if (c / "data" / "startup.cfg").is_file() and c not in out:
                out.append(c)
        except OSError:
            continue
    return out


def running(game: Path) -> bool:
    from ..app.guard import game_running

    try:
        return game_running(game)
    except Exception:
        return False


def _state_file() -> Path:
    return paths.data_dir() / "recorders" / "il2" / "installed.json"


def _load_state() -> dict:
    try:
        return json.loads(_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(doc: dict) -> None:
    f = _state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(doc, indent=1), encoding="utf-8")


def install(game: Path, *, decimation: int = 1, telemetry_port: int = 41996, motion_port: int | None = 41997,
            chat: bool = True, apply: bool = True) -> list[str]:
    cfg = Path(game) / "data" / "startup.cfg"
    if running(game):
        return [f"{game}: the game is running; close it first (it rewrites startup.cfg when it closes)"]
    raw = cfg.read_bytes()
    text = raw.decode("utf-8", errors="surrogateescape")
    new, changes = plan(text, decimation=decimation, telemetry_port=telemetry_port, motion_port=motion_port,
                        chat=chat)
    if not changes:
        return [f"{cfg}: already on"]
    if apply:
        backup = cfg.with_name(cfg.name + BACKUP)
        if not backup.exists():
            backup.write_bytes(raw)
        cfg.write_bytes(new.encode("utf-8", errors="surrogateescape"))
        state = _load_state()
        noted = state.setdefault(str(cfg), [])
        noted += [ch.__dict__ for ch in changes]
        _save_state(state)
    return [f"{cfg}: {ch.text()}" for ch in changes]


def remove(game: Path, *, apply: bool = True) -> list[str]:
    cfg = Path(game) / "data" / "startup.cfg"
    if running(game):
        return [f"{game}: the game is running; close it first"]
    state = _load_state()
    noted = state.get(str(cfg), [])
    if not noted:
        return [f"{cfg}: nothing of the recorder's to undo"]
    text = cfg.read_bytes().decode("utf-8", errors="surrogateescape")
    new, done = undo(text, noted)
    if apply:
        cfg.write_bytes(new.encode("utf-8", errors="surrogateescape"))
        state.pop(str(cfg), None)
        _save_state(state)
    return [f"{cfg}: {d}" for d in done]


def report_folders(game: Path) -> list[Path]:
    """Where the game writes mission reports: `text_log_folder` (relative to data) and the usual places."""
    data = Path(game) / "data"
    out = []
    try:
        c = Cfg(( data / "startup.cfg").read_text(encoding="utf-8", errors="replace"))
        rel = c.get("system", "text_log_folder")
    except OSError:
        rel = None
    for r in ([rel] if rel else []) + ["logs\\txt\\", "logs\\"]:
        p = data / r.replace("\\\\", "\\").replace("\\", "/").strip("/")
        if p.is_dir() and p not in out:
            out.append(p)
    return out


def chat_folders(game: Path) -> list[Path]:
    data = Path(game) / "data"
    try:
        rel = Cfg((data / "startup.cfg").read_text(encoding="utf-8", errors="replace")).get("system", "chatlog_folder")
    except OSError:
        rel = None
    out = []
    for r in ([rel] if rel else []) + ["logs\\chat\\"]:
        p = data / r.replace("\\\\", "\\").replace("\\", "/").strip("/")
        if p.is_dir() and p not in out:
            out.append(p)
    return out


def track_folders(game: Path) -> list[Path]:
    p = Path(game) / "data" / "Tracks"
    return [p] if p.is_dir() else []


def status(game: Path, telemetry_port: int = 41996, motion_port: int | None = 41997) -> dict:
    cfg = Path(game) / "data" / "startup.cfg"
    c = Cfg(cfg.read_text(encoding="utf-8", errors="replace"))
    tel = {k: v for _i, _ind, k, v in c.items("telemetrydevice")}
    mot = {k: v for _i, _ind, k, v in c.items("motiondevice")}
    doc = {
        "game": str(game),
        "running": running(game),
        "mission_text_log": c.get("system", "mission_text_log"),
        "chatlog": c.get("system", "chatlog"),
        "tacviewrecord": c.get("track_record", "tacviewrecord"),
        "telemetry": tel,
        "telemetry_ours": f"127.0.0.1:{telemetry_port}" in tel.values(),
        "motion": mot,
        "motion_ours": bool(motion_port) and f"127.0.0.1:{motion_port}" in mot.values(),
        "backup": cfg.with_name(cfg.name + BACKUP).exists(),
        "noted_changes": len(_load_state().get(str(cfg), [])),
        "report_folders": [str(p) for p in report_folders(game)],
        "track_folders": [str(p) for p in track_folders(game)],
    }
    try:
        dec = int(float(tel.get("decimation", "2")))
        doc["telemetry_rate_hz"] = round(50.0 / max(1, dec), 3)
    except ValueError:
        pass
    doc["ready"] = bool(doc["mission_text_log"] == "1" and doc["tacviewrecord"] == "1" and doc["telemetry_ours"]
                        and (tel.get("enable", "").lower() in ("true", "1")))
    return doc
