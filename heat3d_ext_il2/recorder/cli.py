"""
`heat3d-il2-level recorder <command>`: the IL-2 flight recorder (docs/recorder.md).

    install   switch the game's outputs on in startup.cfg (backup + noted changes; not while the game runs)
    remove    take exactly those changes back
    status    what is on, where the files go
    record    the live listener: telemetry + motion UDP into capture files (with --watch: convert as missions end)
    convert   one mission (report, ACMI, captures) into one .3dheat
    watch     convert finished missions by themselves
    inventory what the game exposes and where each item is recorded (exposed vs recorded, Tacview vs ours)
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from pathlib import Path

from . import RECORDER_VERSION, cfg
from .capture import MOTION_PORT, TELEMETRY_PORT, Listener
from .merge import Options, convert
from .report import find_missions
from .watch import default_captures, default_out, pick_acmi, pick_captures, pick_chat, mission_span, run_once, watch

#: The rates offered (Hz) and the game's decimation for each (50 Hz / decimation).
RATES = {"50": 1, "25": 2, "16.7": 3, "12.5": 4, "10": 5, "5": 10, "2": 25, "1": 50}


def decimation_of(rate: str) -> int:
    if rate in RATES:
        return RATES[rate]
    try:
        return max(1, min(50, round(50.0 / float(rate))))
    except (ValueError, ZeroDivisionError):
        raise SystemExit(f"--rate: a number of Hz between 1 and 50, not {rate!r}")


def _games(args) -> list[Path]:
    return cfg.installs(args.game)


def _opts(args) -> Options:
    return Options(table_rate=float(getattr(args, "table_rate", 0) or 0),
                   level_dirs=[Path(p) for p in (getattr(args, "levels", None) or [])],
                   games=_games(args), map_hint=getattr(args, "map", None))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="heat3d-il2-level recorder",
                                 description="IL-2 flight recorder: every unit, event, state and the own aircraft's "
                                             "telemetry of a mission in one .3dheat (read-only)")
    ap.add_argument("--version", action="version", version=f"heat3d-il2 recorder {RECORDER_VERSION}")
    sub = ap.add_subparsers(dest="cmd")

    def game_arg(p):
        p.add_argument("--game", action="append", help="an IL-2 folder (repeatable; default: found through Steam)")

    i = sub.add_parser("install", help="switch the game's outputs on (startup.cfg; backup + undo)")
    game_arg(i)
    i.add_argument("--rate", default="50", help="telemetry/motion rate in Hz (50, 25, 16.7, 12.5, 10, 5, 2, 1; "
                                                "default 50 = everything the game sends)")
    i.add_argument("--port", type=int, default=TELEMETRY_PORT)
    i.add_argument("--motion-port", type=int, default=MOTION_PORT)
    i.add_argument("--no-motion", action="store_true", help="leave the motion output alone")
    i.add_argument("--no-chat", action="store_true", help="leave the chat log off")
    i.add_argument("--dry-run", action="store_true", help="only say what would change")

    r = sub.add_parser("remove", help="take the recorder's changes back")
    game_arg(r)
    r.add_argument("--dry-run", action="store_true")

    s = sub.add_parser("status", help="what is on, where the files go")
    game_arg(s)
    s.add_argument("--json", action="store_true")

    rec = sub.add_parser("record", help="the live listener (runs until stopped)")
    game_arg(rec)
    rec.add_argument("--port", type=int, default=TELEMETRY_PORT)
    rec.add_argument("--motion-port", type=int, default=MOTION_PORT)
    rec.add_argument("--captures", type=Path, default=None, help="where capture files go")
    rec.add_argument("--watch", action="store_true", help="also convert missions as they end")
    rec.add_argument("-o", "--out", type=Path, default=None, help="where .3dheat files go (with --watch)")
    rec.add_argument("--table-rate", type=float, default=0.0, help="unit rows a second in the table (0 = every frame)")
    rec.add_argument("--levels", action="append")

    c = sub.add_parser("convert", help="one mission into one .3dheat")
    game_arg(c)
    c.add_argument("--report", action="append", help="a missionReport(...)[n].txt or a folder (default: the newest "
                                                     "finished mission of the installs)")
    c.add_argument("--acmi", type=Path, help="the game's .acmi of the mission (default: found by time)")
    c.add_argument("--capture", action="append", type=Path, help="capture files (default: found by time)")
    c.add_argument("--captures", type=Path, default=None)
    c.add_argument("--chat", action="append", type=Path)
    c.add_argument("--map", help="the map folder (landscape_stalin_w ...) when the mission file is not here")
    c.add_argument("--levels", action="append", help="3DHeat levels folders holding il2/<map>/<map>.json")
    c.add_argument("--table-rate", type=float, default=0.0, help="unit rows a second in the table (0 = every frame)")
    c.add_argument("--all", action="store_true", help="every mission found, not only the newest")
    c.add_argument("-o", "--out", type=Path, default=None)

    w = sub.add_parser("watch", help="convert finished missions by themselves")
    game_arg(w)
    w.add_argument("-o", "--out", type=Path, default=None)
    w.add_argument("--captures", type=Path, default=None)
    w.add_argument("--table-rate", type=float, default=0.0)
    w.add_argument("--levels", action="append")
    w.add_argument("--settle", type=float, default=60.0, help="seconds a mission's files rest before converting")
    w.add_argument("--interval", type=float, default=15.0)
    w.add_argument("--once", action="store_true")

    inv = sub.add_parser("inventory", help="exposed vs recorded, Tacview vs ours")
    inv.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd is None:
        ap.print_help()
        return 2

    if args.cmd in ("install", "remove", "status"):
        games = _games(args)
        if not games:
            print("IL-2 not found: pass --game <folder>", file=sys.stderr)
            return 2
        code = 0
        for g in games:
            if args.cmd == "install":
                lines = cfg.install(g, decimation=decimation_of(args.rate), telemetry_port=args.port,
                                    motion_port=None if args.no_motion else args.motion_port, chat=not args.no_chat,
                                    apply=not args.dry_run)
            elif args.cmd == "remove":
                lines = cfg.remove(g, apply=not args.dry_run)
            else:
                doc = cfg.status(g)
                if args.json:
                    print(json.dumps(doc, indent=1))
                    continue
                lines = [f"{g}: {'ready' if doc['ready'] else 'not set up (run: recorder install)'}"
                         + (" - the game is running" if doc["running"] else ""),
                         f"  mission reports: {'on' if doc['mission_text_log'] == '1' else 'off'} "
                         f"({', '.join(doc['report_folders']) or 'no folder yet'})",
                         f"  game's Tacview recording: {'on' if doc['tacviewrecord'] == '1' else 'off'}",
                         f"  telemetry to the recorder: {'yes' if doc['telemetry_ours'] else 'no'}"
                         f" at {doc.get('telemetry_rate_hz', '?')} Hz",
                         f"  motion to the recorder: {'yes' if doc['motion_ours'] else 'no'}",
                         f"  chat log: {'on' if doc['chatlog'] == '1' else 'off'}"]
            for line in lines:
                print(line)
                if "running" in line and args.cmd != "status":
                    code = 1
        return code

    if args.cmd == "inventory":
        from .inventory import coverage

        cov = coverage()
        if args.json:
            print(json.dumps(cov, indent=1))
        else:
            for row in cov["report"]:
                print(f"AType {row['atype']:>2}  {row['format'][:70]:<70}  -> {row['recorded']}")
            for row in cov["telemetry_indicators"]:
                print(f"indicator {row['id']:>2} {row['name']:<15} -> {row['column']} ({row['unit']})")
            for row in cov["telemetry_events"]:
                print(f"event {row['id']:>2} {row['name']:<15} -> {row['event']}")
            for row in cov["not_exposed"]:
                print(f"not exposed: {row['what']}: {row['why']}")
        return 0

    out = args.out or default_out()
    captures = getattr(args, "captures", None) or default_captures()

    if args.cmd == "convert":
        games = _games(args)
        opts = _opts(args)
        if args.report:
            ms = find_missions([Path(p) for p in args.report])
        else:
            ms = find_missions([d for g in games for d in cfg.report_folders(g)])
        if not args.all:
            ms = ms[-1:]
        if not ms and args.acmi is None:
            print("no mission report found (switch them on: recorder install), and no --acmi", file=sys.stderr)
            return 2
        failed = 0
        for m in ms or [None]:
            span = mission_span(m) if m else None
            acmi = args.acmi
            if acmi is None and span:
                acmi = pick_acmi(span, sorted(p for g in games for d in cfg.track_folders(g) for p in d.glob("*.acmi")),
                                 set())
            caps = args.capture if args.capture else (pick_captures(span, captures) if span else [])
            chats = args.chat or (pick_chat(span, [d for g in games for d in cfg.chat_folders(g)]) if span else [])
            try:
                p = convert(m, acmi, caps, out, opts, chats)
                print(f"ok {p}")
            except Exception as e:
                failed += 1
                print(f"failed {m.stamp if m else acmi}: {type(e).__name__}: {e}")
        return 1 if failed else 0

    if args.cmd == "watch":
        games = _games(args)
        if args.once:
            run_once(games, out, captures, _opts(args), args.settle)
            return 0
        watch(games, out, captures, _opts(args), args.interval, args.settle)
        return 0

    if args.cmd == "record":
        games = _games(args)
        header = {}
        for g in games:
            try:
                st = cfg.status(g)
                header.setdefault("decimation", st["telemetry"].get("decimation"))
                header.setdefault("installs", []).append({"game": str(g), "ready": st["ready"]})
                if not st["ready"]:
                    print(f"note: {g} is not set up for the recorder yet (run: recorder install)")
            except OSError:
                pass
        lis = Listener(captures, args.port, args.motion_port or None, header=header,
                       log=lambda s: print(s, flush=True))
        try:
            lis.open()
        except OSError as e:
            print(f"cannot listen on port {args.port}/{args.motion_port}: {e} (is another recorder running?)",
                  file=sys.stderr)
            return 2
        stop = threading.Event()
        if args.watch:
            t = threading.Thread(target=watch, args=(games, out, captures, _opts(args)),
                                 kwargs={"stop": stop, "log": lambda s: print(s, flush=True)}, daemon=True)
            t.start()

        def _stop(*_a):
            lis.stop()
            stop.set()

        for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", None)):
            if sig is not None:
                try:
                    signal.signal(sig, _stop)
                except (ValueError, OSError):
                    pass
        print("recording; stop with Ctrl+C or the window's Stop", flush=True)
        lis.run()
        stop.set()
        print(f"stopped: {lis.total['datagrams']} datagrams in {len(lis.files)} file(s)", flush=True)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
