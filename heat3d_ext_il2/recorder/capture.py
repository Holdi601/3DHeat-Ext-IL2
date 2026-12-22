"""
The live listener (`recorder record`): every telemetry and motion datagram the game sends, whole, with the time it
arrived, in an append-only capture file (`<captures>/il2-<YYYYmmdd-HHMMSS>.il2cap`). Nothing is decoded on the way
in, so the listener costs next to nothing and a game update's new fields are still in the file.

File: the line `HEAT3D-IL2-CAPTURE 1`, one JSON line (when, ports, the decimation the game was set to, the
machine's UTC offset, the recorder's version), then records `<d arrival unix s><B source><H length><bytes>`:
source 1 telemetry, 2 motion, 3 a JSON note of the recorder (its measured cost every 10 s), 4 a datagram of
another kind. The file is flushed twice a second, so a stopped (killed) recorder loses at most half a second; a
cut-off last record is skipped by the reader. A new file starts after `split_s` of silence (the next mission).

Its own cost is measured and written into the file: CPU seconds over wall seconds of the listener, the time spent
per datagram (p50/p99/max microseconds), datagrams and bytes; the converter writes it into the `.3dheat`.
"""

from __future__ import annotations

import json
import os
import select
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

from . import RECORDER_VERSION
from .telemetry import MOTION_ID, TELEMETRY_ID

MAGIC = b"HEAT3D-IL2-CAPTURE 1\n"
REC = struct.Struct("<dBH")
SRC_TELEMETRY, SRC_MOTION, SRC_NOTE, SRC_OTHER = 1, 2, 3, 4
TELEMETRY_PORT, MOTION_PORT = 41996, 41997


def utc_offset() -> float:
    off = datetime.fromtimestamp(time.time()).astimezone().utcoffset()
    return off.total_seconds() if off is not None else 0.0


class CaptureWriter:
    def __init__(self, path: Path, header: dict):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.f = self.path.open("ab")
        if self.f.tell() == 0:
            self.f.write(MAGIC + json.dumps(header).encode() + b"\n")
        self.last_flush = time.monotonic()
        self.records = 0

    def add(self, arrival: float, source: int, data: bytes) -> None:
        self.f.write(REC.pack(arrival, source, len(data)) + data)
        self.records += 1
        now = time.monotonic()
        if now - self.last_flush >= 0.5:
            self.f.flush()
            self.last_flush = now

    def note(self, doc: dict) -> None:
        self.add(time.time(), SRC_NOTE, json.dumps(doc).encode())
        self.f.flush()

    def close(self) -> None:
        try:
            self.f.flush()
            self.f.close()
        except OSError:
            pass


@dataclass
class Capture:
    path: Path
    header: dict
    #: (arrival, source, bytes) of every record, in file order.
    records: list[tuple[float, int, bytes]] = field(default_factory=list)
    cut: bool = False  # the last record was cut off (a killed recorder)

    def first(self) -> float | None:
        return next((a for a, s, _ in self.records if s in (SRC_TELEMETRY, SRC_MOTION)), None)

    def last(self) -> float | None:
        return next((a for a, s, _ in reversed(self.records) if s in (SRC_TELEMETRY, SRC_MOTION)), None)

    def notes(self) -> list[dict]:
        out = []
        for _a, s, b in self.records:
            if s == SRC_NOTE:
                try:
                    out.append(json.loads(b))
                except ValueError:
                    pass
        return out


def read_capture(path: Path) -> Capture:
    data = Path(path).read_bytes()
    if not data.startswith(MAGIC):
        raise ValueError(f"{path}: not a capture file")
    nl = data.index(b"\n", len(MAGIC))
    header = json.loads(data[len(MAGIC):nl])
    cap = Capture(Path(path), header)
    off = nl + 1
    while off + REC.size <= len(data):
        arrival, src, n = REC.unpack_from(data, off)
        off += REC.size
        if off + n > len(data):
            cap.cut = True
            break
        cap.records.append((arrival, src, data[off:off + n]))
        off += n
    else:
        cap.cut = off != len(data)
    return cap


def capture_span(path: Path) -> tuple[float, float] | None:
    """(first, last) arrival of a capture file's datagrams; the header's start and the file's mtime when it has
    none yet. Cheap enough for the watcher (reads the file once)."""
    try:
        c = read_capture(path)
    except (OSError, ValueError):
        return None
    a, b = c.first(), c.last()
    if a is None:
        return None
    return a, b


def _source(data: bytes) -> int:
    if len(data) >= 4:
        pid = struct.unpack_from("<I", data)[0]
        if pid == TELEMETRY_ID:
            return SRC_TELEMETRY
        if pid == MOTION_ID:
            return SRC_MOTION
    return SRC_OTHER


def _percentile(v: list[float], q: float) -> float:
    if not v:
        return 0.0
    s = sorted(v)
    return s[min(len(s) - 1, int(q * (len(s) - 1) + 0.5))]


class Listener:
    """Two UDP sockets (telemetry, motion) on 127.0.0.1 into capture files; runs until `stop()`."""

    def __init__(self, folder: Path, telemetry_port: int = TELEMETRY_PORT, motion_port: int | None = MOTION_PORT,
                 split_s: float = 120.0, header: dict | None = None, log: Callable[[str], None] = print,
                 host: str = "127.0.0.1"):
        self.folder = Path(folder)
        self.ports = {"telemetry": telemetry_port, "motion": motion_port}
        self.split_s = split_s
        self.extra = header or {}
        self.log = log
        self.host = host
        self.socks: list[socket.socket] = []
        self.writer: CaptureWriter | None = None
        self.heard = 0.0
        self.stopping = threading.Event()
        self.files: list[Path] = []
        self._reset_cost()

    def _reset_cost(self) -> None:
        self.cost_t0 = time.monotonic()
        self.cpu0 = time.process_time()
        self.per: list[float] = []
        self.n = 0
        self.bytes = 0
        self.total = {"datagrams": 0, "bytes": 0}

    def open(self) -> None:
        for name, port in self.ports.items():
            if port is None:
                continue
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
            except OSError:
                pass
            s.bind((self.host, port))
            s.setblocking(False)
            self.socks.append(s)
            self.log(f"listening for the game's {name} output on {self.host}:{s.getsockname()[1]}")

    def bound_ports(self) -> list[int]:
        return [s.getsockname()[1] for s in self.socks]

    def _new_file(self, now: float) -> None:
        if self.writer:
            self.writer.close()
        name = f"il2-{datetime.fromtimestamp(now).strftime('%Y%m%d-%H%M%S')}.il2cap"
        path = self.folder / name
        header = {"started": now, "utc_offset_s": utc_offset(), "ports": self.ports, "recorder": RECORDER_VERSION,
                  "pid": os.getpid()} | self.extra
        self.writer = CaptureWriter(path, header)
        self.files.append(path)
        self.log(f"recording into {path}")

    def _cost_note(self, final: bool = False) -> None:
        if not self.writer:
            return
        wall = max(1e-9, time.monotonic() - self.cost_t0)
        cpu = time.process_time() - self.cpu0
        doc = {"cost": {"wall_s": round(wall, 3), "cpu_s": round(cpu, 4), "cpu_share": round(cpu / wall, 6),
                        "datagrams": self.n, "bytes": self.bytes, "rate_hz": round(self.n / wall, 2),
                        "per_datagram_us": {"p50": round(_percentile(self.per, 0.5) * 1e6, 2),
                                            "p99": round(_percentile(self.per, 0.99) * 1e6, 2),
                                            "max": round(max(self.per, default=0.0) * 1e6, 2)}},
               "final": final}
        self.writer.note(doc)
        self.cost_t0, self.cpu0, self.per, self.n, self.bytes = time.monotonic(), time.process_time(), [], 0, 0

    def poll_once(self) -> int:
        """Read what waits on the sockets (blocking up to 0.25 s on the first). Returns datagrams read."""
        got = 0
        try:
            ready, _w, _x = select.select(self.socks, [], [], 0.25)
        except (OSError, ValueError):
            ready = []
        for s in ready:
            while True:
                try:
                    data, _addr = s.recvfrom(65535)
                except (BlockingIOError, socket.timeout):
                    break
                except OSError:  # Windows: a port the game sent to while nobody listened (ICMP reset)
                    break
                t0 = time.perf_counter()
                now = time.time()
                if self.writer is None or (self.heard and now - self.heard > self.split_s):
                    self._cost_note(final=True)
                    self._new_file(now)
                self.heard = now
                self.writer.add(now, _source(data), data)
                self.per.append(time.perf_counter() - t0)
                self.n += 1
                self.bytes += len(data)
                self.total["datagrams"] += 1
                self.total["bytes"] += len(data)
                got += 1
        if self.writer and time.monotonic() - self.cost_t0 >= 10:
            self._cost_note()
        return got

    def run(self) -> None:
        if not self.socks:
            self.open()
        try:
            while not self.stopping.is_set():
                self.poll_once()
        finally:
            self.close()

    def stop(self) -> None:
        self.stopping.set()

    def close(self) -> None:
        self._cost_note(final=True)
        if self.writer:
            self.writer.close()
            self.writer = None
        for s in self.socks:
            s.close()
        self.socks = []


def iter_captures(folder: Path) -> Iterator[Path]:
    d = Path(folder)
    if d.is_dir():
        yield from sorted(d.glob("*.il2cap"))
