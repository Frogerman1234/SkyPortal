"""Always-on packet recorder.

  worker thread --(tuple append)--> deque --> writer thread --> logs/*.log
                                                     `--> .live, read by the UI

The worker only appends a tuple. Decoding, hex, text and disk all happen on the
writer thread. deque.append and popleft are atomic, so there is no lock, and a
full queue silently drops its oldest record (counted, and noted in the log).

The writer deliberately keeps normal OS priority. Python threads share one lock,
and a low-priority thread that Windows pauses while holding it would stall the
packet worker, which is the very thing this design has to avoid.
"""
from __future__ import annotations

import atexit
import logging
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

from . import protocol as P

log = logging.getLogger(__name__)

TX, RX, INT = "TX", "RX", "INT"
VIRTUAL, PASSTHRU, CACHED_S = "VIRTUAL", "PASSTHRU", "CACHED_S"
QUEUE_SIZE = 4096
MAX_FILES = 5
MAX_BYTES = 25 * 1024 * 1024
FLUSH_S = 0.25
CHECKPOINT_S = 30.0  # write a long unchanged run this often, in case of a crash
PATTERN = "portal_txrx_*.log"
OLD_PATTERN = "portal_txrx_*.jsonl"  # 1.1.0 wrote these; they count towards the five
HEADER = """\
# SkyPortal packet log. One record per line, columns split by spaces, '-' = none.
# date time dir path cmd slot seq count summary | 32 raw bytes in hex
# TX = Xenia to portal, RX = portal to Xenia, INT = SkyPortal itself, EVT = remark
# grep ' EVT ' FILE          grep -v ' CACHED_S ' FILE          awk '$5=="W"' FILE
"""
_STATE = {P.PRESENT: "present", P.REMOVED: "removed", P.ARRIVED: "arrived"}
_PORTAL_NAMES: dict[bytes, str] = {}


def _portal_name(msg: bytes) -> str:
    if not _PORTAL_NAMES:
        from .profiles import PROFILES
        _PORTAL_NAMES.update({p.portal_id: p.name for p in PROFILES.values()})
    for pid in sorted(_PORTAL_NAMES, key=len, reverse=True):
        if msg[1:1 + len(pid)] == pid:
            return f"Portal ID {pid.hex(' ').upper()} ({_PORTAL_NAMES[pid]})"
    return f"Portal ID {msg[1:5].hex(' ').upper()}"


def decode(direction: str, frame: bytes) -> tuple[str, int | None, int | None, str]:
    """(cmd, slot, seq, summary) for a raw 32-byte frame."""
    parsed = P.parse(frame)
    msg = parsed.msg
    if parsed.kind == "audio":
        return "0x17", None, None, "Speaker audio"
    if parsed.kind == "unknown" or msg[0] not in P.COMMANDS:
        return f"0x{msg[0]:02X}", None, None, "Unknown frame"
    cmd = chr(msg[0])
    if cmd == "S" and direction == RX:
        states = P.unpack_slots(int.from_bytes(msg[1:5], "little"))
        mask = sum(1 << i for i, s in enumerate(states) if s & 1)
        text = ", ".join(f"{i} {_STATE[s]}" for i, s in enumerate(states) if s)
        return cmd, None, msg[5], f"Slots 0x{mask:04X}" + (f": {text}" if text else ": empty")
    if cmd == "S":
        return cmd, None, None, "Status request"
    if cmd in "QW":
        slot, text = P.slot_of(msg[1]), f"Block {msg[2]}"
        reply = msg[1] & 0x10 and any(msg[3:19])
        if direction != TX and not msg[1] & 0x30:
            text += ", no figure"
        elif cmd == "Q" and msg[2] == 1 and reply:
            text += (f", figure {int.from_bytes(msg[3:5], 'little')}"
                     f" variant {int.from_bytes(msg[15:17], 'little')}")
        return cmd, slot, None, text
    if cmd == "R":
        return cmd, None, None, _portal_name(msg) if any(msg[1:5]) else "Reset"
    if cmd == "A":
        return cmd, None, None, "Activate" if msg[1] else "Deactivate"
    if cmd == "C":
        return cmd, None, None, "#%02X%02X%02X" % tuple(msg[1:4])
    return cmd, None, None, {"J": "Light sync", "L": "Side light", "M": "Speaker query"}.get(cmd, "")


def format_line(row: dict, start: datetime) -> str:
    """One text line. The first eight columns never contain spaces, and '|'
    appears only once, so grep, awk and cut can rely on both."""
    def clock(ms: float) -> datetime:
        return start + timedelta(milliseconds=ms)

    def stamp(t: datetime, form: str) -> str:
        return f"{t:{form}}.{t.microsecond // 1000:03d}"

    count = row.get("repeat_count", 1)
    summary = " ".join(row["summary"].replace("|", "/").split())
    if count > 1:
        summary += f" (until {stamp(clock(row['last_t_ms']), '%H:%M:%S')})"
    slot, seq = ("-" if row[k] is None else row[k] for k in ("slot", "seq"))
    raw = row["hex"].upper()
    raw = " ".join(raw[i:i + 2] for i in range(0, len(raw), 2)) or "-"
    return (f"{stamp(clock(row['t_ms']), '%Y-%m-%d %H:%M:%S')} {row['dir']:<3} {row['path']:<8} "
            f"{row['cmd']:<4} {slot!s:<2} {seq!s:<3} {f'x{count}':<6} {summary:<32} | {raw}")


class PacketLog:
    def __init__(self, folder: Path, on_error=lambda text: None, max_bytes: int = MAX_BYTES) -> None:
        self.folder = Path(folder)
        self.live: deque = deque(maxlen=QUEUE_SIZE)  # row dicts for the UI
        self._queue: deque = deque(maxlen=QUEUE_SIZE)
        self._notes: deque = deque(maxlen=256)
        self._pushed = self._popped = self._lost = 0
        self._t0 = time.perf_counter()
        self.start_time = datetime.now()  # the wall clock at t_ms = 0
        self._runs: dict[str, dict] = {}  # open "S" and audio runs
        self._file = None
        self._size = 0
        self._max_bytes, self._on_error = max_bytes, on_error
        self._failing = False
        self._stop = threading.Event()
        self._stop_lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="packet-log", daemon=True)

    # ---- packet worker ---------------------------------------------------
    def put(self, now: float, direction: str, path: str, frame: bytes, count: int = 1) -> None:
        self._pushed += 1
        self._queue.append((now, direction, path, frame, count))

    def event(self, now: float, path: str, text: str) -> None:
        """A remark from the app itself, such as a slow answer."""
        self.put(now, INT, path, text)

    def note(self, text: str) -> None:
        """Like event(), but callable from any thread."""
        self._notes.append((time.perf_counter(), INT, VIRTUAL, text, 1))

    # ---- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        self._thread.start()
        atexit.register(self.stop)

    def stop(self) -> None:
        """Drain, flush and close. Safe to call twice."""
        with self._stop_lock:
            if self._stop.is_set():
                return
            self._stop.set()
            if self._thread.is_alive():
                self._thread.join(5)
            atexit.unregister(self.stop)

    # ---- writer thread -------------------------------------------------------
    def _run(self) -> None:
        while not self._stop.wait(FLUSH_S):
            self._drain()
        self._drain(final=True)
        if self._file:
            self._file.close()
            self._file = None

    def _drain(self, final: bool = False) -> None:
        try:
            lines = self._collect(final)
            if lines:
                self._write(lines)
            self._failing = False
        except OSError as e:
            if not self._failing:  # say it once, keep trying quietly
                self._failing = True
                self._on_error(f"Packet log cannot be written: {e}")
            if self._file:
                try:
                    self._file.close()
                except OSError:
                    pass
                self._file = None
        except Exception:
            log.exception("packet log")

    def _collect(self, final: bool) -> list[dict]:
        out: list[dict] = []
        live_s: dict | None = None
        batch = []
        for _ in range(QUEUE_SIZE):
            try:
                batch.append(self._queue.popleft())
            except IndexError:
                break
        self._popped += len(batch)
        while self._notes:
            batch.append(self._notes.popleft())
        batch.sort(key=lambda record: record[0])
        for now, direction, path, frame, count in batch:
            t = round((now - self._t0) * 1000, 1)
            if isinstance(frame, str):
                row = {"t_ms": t, "dir": direction, "path": path, "cmd": "EVT", "slot": None,
                       "seq": None, "summary": frame, "hex": ""}
                kind = None
            else:
                cmd, slot, seq, summary = decode(direction, frame)
                row = {"t_ms": t, "dir": direction, "path": path, "cmd": cmd, "slot": slot,
                       "seq": seq, "summary": summary, "hex": frame.hex()}
                kind = ("S" if cmd == "S" and direction == RX else
                        "audio" if cmd == "0x17" else None)
            if kind is None:
                # Anything else ends the runs, so the file keeps its order.
                self._close_runs(out)
                out.append(row)
                self.live.append(row)
                live_s = None
                continue
            row["repeat_count"], row["last_t_ms"] = count, t
            # The table gets one row per batch, so its poll counter stays live.
            if kind == "S":
                if live_s and live_s["summary"] == summary:
                    live_s["repeat_count"] += count
                    live_s["last_t_ms"] = t
                else:
                    live_s = dict(row)
                    self.live.append(live_s)
            else:
                self.live.append(dict(row))
            run = self._runs.get(kind)
            if run and (run["summary"], run["path"], run["dir"]) == (summary, path, direction):
                run["repeat_count"] += count
                run["last_t_ms"] = t
            else:
                if run:
                    out.append(run)
                self._runs[kind] = row
        lost = self._pushed - self._popped - len(self._queue)
        if lost > self._lost:
            out.append({"t_ms": round((time.perf_counter() - self._t0) * 1000, 1), "dir": INT,
                        "path": VIRTUAL, "cmd": "EVT", "slot": None, "seq": None,
                        "summary": f"Log queue overflowed, {lost - self._lost} records lost", "hex": ""})
            self._lost = lost
        horizon = 0.0 if final else CHECKPOINT_S * 1000
        self._close_runs(out, horizon)
        return out

    def _close_runs(self, out: list, older_than_ms: float = 0.0) -> None:
        for kind, run in list(self._runs.items()):
            if run["last_t_ms"] - run["t_ms"] >= older_than_ms:
                out.append(self._runs.pop(kind))

    def _write(self, rows: list[dict]) -> None:
        for row in rows:
            data = format_line(row, self.start_time).encode() + b"\n"
            if self._file is None or self._size + len(data) > self._max_bytes:
                self._open()
            self._file.write(data)
            self._size += len(data)
        self._file.flush()

    def _open(self) -> None:
        if self._file:
            self._file.close()
            self._file = None
        self.folder.mkdir(parents=True, exist_ok=True)
        old = sorted([*self.folder.glob(PATTERN), *self.folder.glob(OLD_PATTERN)])
        for path in old[:max(0, len(old) - (MAX_FILES - 1))]:
            try:
                path.unlink()
            except OSError as e:  # open in another program; next time
                log.warning("could not delete %s: %s", path.name, e)
        stem = f"portal_txrx_{datetime.now():%Y%m%d_%H%M%S}"
        # Several files in one second get _002, _003... Count on from the newest,
        # since the earlier ones may already be pruned.
        same = [p for p in old if p.stem.startswith(stem)]
        n = 1
        if same:
            tail = same[-1].stem[len(stem) + 1:]
            n = (int(tail) if tail.isdigit() else 1) + 1
        path = self.folder / (f"{stem}.log" if n == 1 else f"{stem}_{n:03d}.log")
        self._file = open(path, "wb")
        self._size = self._file.write(HEADER.encode())


class ErrorsToPacketLog(logging.Handler):
    """Copies app warnings and errors into the packet log as EVT rows, so one file
    shows a failure next to the traffic around it. Tracebacks go to skyportal.log."""

    def __init__(self, packets: PacketLog) -> None:
        super().__init__(logging.WARNING)
        self._packets = packets

    def emit(self, record: logging.LogRecord) -> None:
        if record.name == __name__:
            return  # our own trouble must not feed itself
        text = f"{record.levelname}: {record.getMessage()}"
        if record.exc_info and record.exc_info[1]:
            text += f" ({type(record.exc_info[1]).__name__}: {record.exc_info[1]})"
        self._packets.note(text[:500])


def choose_folder(app: Path, home: Path) -> Path:
    """logs/ next to the app, or in the settings folder if that is read-only."""
    folder = app / "logs"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".probe"
        probe.write_bytes(b"")
        probe.unlink()
        return folder
    except OSError:
        return home / "logs"
