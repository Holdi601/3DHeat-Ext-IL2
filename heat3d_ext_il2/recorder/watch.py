"""
Finished missions found and converted by themselves (`recorder watch`, and `recorder record --watch`).

A mission is finished when its report pieces have not changed for `settle_s` (the game writes a new piece every
few seconds while it runs) and its last line is the mission's end, or they have rested twice as long. Its ACMI is
the game's recording whose time span meets the mission's (Tracks folder, settled too); its captures are the
recorder's files whose datagrams fall in it; its chat log the one written in it. Each mission is converted once
(noted in the recorder's data folder; a changed report converts again). An ACMI no report claims is converted on
its own.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

from ..app import paths
from . import acmi as acmi_mod
from . import cfg
from .capture import capture_span, iter_captures
from .merge import Options, convert
from .report import Mission, find_missions, parse_line


def default_captures() -> Path:
    return paths.data_dir() / "recorders" / "il2" / "captures"


def default_out() -> Path:
    """Where converted missions go: the 3DHeat library's own folder for the game (it lists them by itself)."""
    return paths.converted_dir("il2")


def _state_file() -> Path:
    return paths.data_dir() / "recorders" / "il2" / "converted.json"


def load_done() -> dict:
    try:
        return json.loads(_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_done(doc: dict) -> None:
    f = _state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(doc, indent=1), encoding="utf-8")


def mission_span(m: Mission) -> tuple[float, float] | None:
    """(start, end) unix seconds: the stamp and the last line's tick."""
    if m.started is None:
        return None
    last = 0.0
    for _f, text in m.lines():
        ln = parse_line(text)
        if ln is not None:
            last = max(last, ln.t)
    return m.started, m.started + last


def _ended(m: Mission) -> bool:
    last = None
    for _f, text in m.lines():
        ln = parse_line(text)
        if ln is not None:
            last = ln
    return last is not None and last.atype == 7


def acmi_span(p: Path) -> tuple[float, float] | None:
    try:
        g = acmi_mod.head_globals(p)
    except (OSError, ValueError):
        return None
    t0 = acmi_mod.recording_time(g)
    if t0 is None:
        t0 = p.stat().st_mtime
    t1 = acmi_mod.last_time(p)
    return t0, (t0 + t1) if t1 is not None else p.stat().st_mtime


def _overlap(a: tuple[float, float], b: tuple[float, float], slack: float = 120.0) -> float:
    return min(a[1], b[1]) + slack - max(a[0], b[0])


def pick_acmi(span: tuple[float, float], files: list[Path], used: set[str]) -> Path | None:
    best, score = None, 0.0
    for p in files:
        if str(p) in used:
            continue
        s = acmi_span(p)
        if s is None:
            continue
        # RecordingTime may be local or UTC: try both readings of its start.
        for shift in (0.0, -_utc_offset(s[0])):
            ov = _overlap(span, (s[0] + shift, s[1] + shift))
            if ov > score:
                best, score = p, ov
    return best


def _utc_offset(t: float) -> float:
    from datetime import datetime

    off = datetime.fromtimestamp(t).astimezone().utcoffset()
    return off.total_seconds() if off is not None else 0.0


def pick_captures(span: tuple[float, float], folder: Path) -> list[Path]:
    out = []
    for p in iter_captures(folder):
        s = capture_span(p)
        if s and _overlap(span, s, 60.0) > 0:
            out.append(p)
    return out


def pick_chat(span: tuple[float, float], folders: list[Path]) -> list[Path]:
    out = []
    for d in folders:
        for p in sorted(d.glob("*.chatlog")):
            try:
                mt = p.stat().st_mtime
            except OSError:
                continue
            if span[0] - 60 <= mt <= span[1] + 3600:
                out.append(p)
    return out


def settled(paths_: list[Path], settle_s: float, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    try:
        return all(now - p.stat().st_mtime >= settle_s for p in paths_)
    except OSError:
        return False


def run_once(games: list[Path], out: Path, captures: Path, opts: Options, settle_s: float = 60.0,
             log: Callable[[str], None] = print, now: float | None = None) -> list[Path]:
    """Convert what is finished and not yet converted. Returns the files written."""
    done = load_done()
    written: list[Path] = []
    report_dirs = [d for g in games for d in cfg.report_folders(g)]
    track_files = sorted(p for g in games for d in cfg.track_folders(g) for p in d.glob("*.acmi"))
    chat_dirs = [d for g in games for d in cfg.chat_folders(g)]
    used: set[str] = set(done.get("acmi_used", []))
    for m in find_missions(report_dirs):
        key = f"report:{m.stamp}"
        stamp = [m.last_write(), sum(p.stat().st_size for p in m.pieces)]
        if done.get(key) == stamp:
            continue
        rest = settle_s if _ended(m) else 2 * settle_s
        if not settled(m.pieces, rest, now):
            continue
        span = mission_span(m)
        if span is None:
            continue
        acmi = pick_acmi(span, [p for p in track_files if settled([p], settle_s, now)], set())
        caps = pick_captures(span, captures)
        chats = pick_chat(span, chat_dirs)
        try:
            path = convert(m, acmi, caps, out, opts, chats, log=log)
            written.append(path)
            log(f"ok {path}")
        except Exception as e:  # one bad mission never stops the watcher
            log(f"failed {m.stamp}: {type(e).__name__}: {e}")
        done[key] = stamp
        if acmi is not None:
            used.add(str(acmi))
    for p in track_files:
        key = f"acmi:{p}"
        if str(p) in used or key in done or not settled([p], 2 * settle_s, now):
            continue
        span = acmi_span(p)
        caps = pick_captures(span, captures) if span else []
        try:
            path = convert(None, p, caps, out, opts, log=log)
            written.append(path)
            log(f"ok {path}")
        except Exception as e:
            log(f"failed {p.name}: {type(e).__name__}: {e}")
        done[key] = True
    done["acmi_used"] = sorted(used)
    save_done(done)
    return written


def watch(games: list[Path], out: Path, captures: Path, opts: Options, interval: float = 15.0, settle_s: float = 60.0,
          stop=None, log: Callable[[str], None] = print) -> None:
    log(f"watching {', '.join(str(g) for g in games) or '(no install found)'} for finished missions -> {out}")
    while stop is None or not stop.is_set():
        try:
            run_once(games, out, captures, opts, settle_s, log)
        except Exception as e:
            log(f"watch: {type(e).__name__}: {e}")
        if stop is not None:
            stop.wait(interval)
        else:
            time.sleep(interval)
