"""Virtual USB portal for an unmodified Xenia Canary.

Canary's built-in libusb only sees real USB devices, so this process exports one
over USB/IP on 127.0.0.1. The usbip-win2 driver plugs it into Windows, Windows
binds WinUSB by itself (Microsoft OS descriptors), and Canary opens it like
hardware. It is a client of the same shared memory as the winusb.dll proxy, in
its own process so GUI work can never delay a USB transfer.

    python -m portal_app.usbip_bridge [--vid 1430 --pid 1F17]
"""
from __future__ import annotations

import argparse
import os
import select
import socket
import struct
import sys
import threading
import time
from collections import deque

from .physical import VIRTUAL_BCD
from .shared_portal import SharedPortal
from .winutil import HIGH, keep_timing

PORT = 3240
BUSID = b"1-1"
VENDOR_CODE = 0x20
GUID = "{6F3C1B52-6A0E-4D0B-9B1D-5A1F5B0C7E31}"
EP_IN, EP_OUT = 1, 2
EPIPE, ECONNRESET = -32, -104
MAX_TRANSFER = 1 << 16
LATE_S = 0.050  # Canary gives up on a read after 100 ms


def _string(text: str) -> bytes:
    raw = text.encode("utf-16-le")
    return bytes((len(raw) + 2, 3)) + raw


class Descriptors:
    def __init__(self, vid: int, pid: int) -> None:
        self.vid, self.pid = vid, pid
        self.device = struct.pack("<BBHBBBBHHHBBBB", 18, 1, 0x0200, 0, 0, 0, 64,
                                  vid, pid, VIRTUAL_BCD, 1, 2, 3, 1)
        # Class FF/00/00: must not match the in-box Xbox controller driver (FF/5D/01).
        body = (bytes((9, 4, 0, 0, 2, 0xFF, 0, 0, 0))
                + bytes((7, 5, 0x81, 3, 32, 0, 1)) + bytes((7, 5, 0x02, 3, 32, 0, 1)))
        self.config = struct.pack("<BBHBBBBB", 9, 2, 9 + len(body), 1, 1, 0, 0x80, 50) + body
        self.strings = {0: b"\x04\x03\x09\x04", 1: _string("SkyPortal"),
                        2: _string("Virtual Portal of Power"), 3: _string("SKYPORTAL0001"),
                        0xEE: _string("MSFT100") + bytes((VENDOR_CODE, 0))}
        self.strings[0xEE] = bytes((18,)) + self.strings[0xEE][1:]
        self.compat_id = (struct.pack("<IHHB7x", 40, 0x0100, 4, 1)
                          + struct.pack("<BB8s8s6x", 0, 1, b"WINUSB", b""))
        name = "DeviceInterfaceGUIDs\0".encode("utf-16-le")
        data = f"{GUID}\0\0".encode("utf-16-le")
        prop = struct.pack("<IIH", 14 + len(name) + len(data), 7, len(name)) + name \
            + struct.pack("<I", len(data)) + data
        self.ext_props = struct.pack("<IHHH", 10 + len(prop), 0x0100, 5, 1) + prop

    def control(self, setup: bytes) -> bytes | None:
        """Data stage for a control request, or None to stall."""
        kind, req, value, index, length = struct.unpack("<BBHHH", setup)
        data = None
        if kind == 0x80 and req == 6:
            data = {1: self.device, 2: self.config, 3: self.strings.get(value & 0xFF)}.get(value >> 8)
        elif kind & 0xE0 == 0xC0 and req == VENDOR_CODE:
            data = {4: self.compat_id, 5: self.ext_props}.get(index)
        elif req == 0 and kind & 0x80 and not kind & 0x60:
            data = b"\0\0"
        elif req == 8 and kind == 0x80:
            data = b"\x01"
        elif req == 10 and kind == 0x81:
            data = b"\0"
        elif not kind & 0xE0:  # SET_CONFIGURATION, SET_INTERFACE, CLEAR_FEATURE...
            data = b""
        return None if data is None else data[:length]


class Bridge:
    def __init__(self, shm: SharedPortal, vid: int, pid: int, port: int = PORT,
                 status_interval: float = 0.004) -> None:
        self.shm, self.desc = shm, Descriptors(vid, pid)
        self.status_interval = status_interval
        self._next_status = 0.0
        self.server = socket.socket()
        if sys.platform == "win32":
            self.server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", port))  # loopback only
        self.server.listen(4)

    def serve_forever(self) -> None:
        while True:
            conn, _ = self.server.accept()
            with conn:
                try:
                    conn.settimeout(5)
                    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    if self._handshake(conn):
                        self.shm.s.late_count = self.shm.s.worst_ms = 0
                        self.shm.s.client_pid = os.getpid()
                        self._session(conn)
                except (OSError, ConnectionError, struct.error) as e:
                    print(f"USB session ended: {e}", flush=True)  # the app logs this
                finally:
                    self.shm.s.client_pid = 0

    @staticmethod
    def _recv(conn, size: int) -> bytes:
        data = bytearray()
        while len(data) < size:
            part = conn.recv(size - len(data))
            if not part:
                raise ConnectionError("detached")
            data += part
        return bytes(data)

    def _device_record(self) -> bytes:
        d = self.desc
        return (b"/skyportal/virtual".ljust(256, b"\0") + BUSID.ljust(32, b"\0")
                + struct.pack(">IIIHHHBBBBBB", 1, 1, 2, d.vid, d.pid, VIRTUAL_BCD,
                              0, 0, 0, 0, 1, 1))

    def _handshake(self, conn) -> bool:
        """Serve one OP request. True when the device was imported."""
        _version, code, _status = struct.unpack(">HHI", self._recv(conn, 8))
        if code == 0x8005:  # list
            conn.sendall(struct.pack(">HHII", 0x0111, 0x0005, 0, 1)
                         + self._device_record() + bytes((0xFF, 0, 0, 0)))
            return False
        if code == 0x8003:  # import
            wanted = self._recv(conn, 32).rstrip(b"\0")
            ok = wanted == BUSID
            conn.sendall(struct.pack(">HHI", 0x0111, 0x0003, 0 if ok else 1)
                         + (self._device_record() if ok else b""))
            return ok
        return False

    @staticmethod
    def _ret_submit(conn, seq: int, status: int, actual: int, data: bytes = b"") -> None:
        conn.sendall(struct.pack(">IIIIIiiiii8x", 3, seq, 0, 0, 0, status, actual, 0, 0, 0) + data)

    def _session(self, conn) -> None:
        waiting: deque = deque()  # [seq, length, asked_at] of IN transfers
        while True:
            self._answer(conn, waiting)
            timeout = 0.001 if waiting else 0.1
            if not select.select([conn], [], [], timeout)[0]:
                continue
            cmd, seq, _dev, direction, ep = struct.unpack(">IIIII", self._recv(conn, 20))
            rest = self._recv(conn, 28)
            if cmd == 2:  # unlink: the host gave up on a transfer
                victim = struct.unpack(">I", rest[:4])[0]
                hit = next((w for w in waiting if w[0] == victim), None)
                if hit:
                    waiting.remove(hit)
                conn.sendall(struct.pack(">IIIIIi24x", 4, seq, 0, 0, 0, ECONNRESET if hit else 0))
                continue
            if cmd != 1:
                raise ConnectionError(f"unexpected USB/IP command {cmd}")
            _flags, length = struct.unpack(">Ii", rest[:8])
            if not 0 <= length <= MAX_TRANSFER:
                raise ConnectionError(f"bad transfer length {length}")
            out = self._recv(conn, length) if direction == 0 and length else b""
            if ep == 0:
                data = self.desc.control(rest[20:28])
                if data is None:
                    self._ret_submit(conn, seq, EPIPE, 0)
                elif direction:
                    data = data[:length]
                    self._ret_submit(conn, seq, 0, len(data), data)
                else:
                    self._ret_submit(conn, seq, 0, length)
            elif ep == EP_OUT and direction == 0:
                self.shm.client_push(out)
                self._ret_submit(conn, seq, 0, length)
            elif ep == EP_IN and direction == 1:
                waiting.append([seq, length, time.perf_counter()])
            else:
                self._ret_submit(conn, seq, EPIPE, 0)

    def _answer(self, conn, waiting: deque) -> None:
        """Replies go out at once. Status frames are paced like real hardware, so
        a game that reads until the portal goes quiet cannot spin forever."""
        if waiting and not self.shm.client_ready():
            for w in waiting:  # no portal to present; that is not lateness
                w[2] = time.perf_counter()
            return
        while waiting:
            frame = self.shm.client_pop_reply()
            if frame is None:
                now = time.perf_counter()
                if now < self._next_status:
                    return
                self._next_status = now + self.status_interval
                frame = self.shm.client_status()
            seq, length, asked = waiting.popleft()
            took = time.perf_counter() - asked
            if took > LATE_S:
                self.shm.s.late_count += 1
            if took * 1000 > self.shm.s.worst_ms:
                self.shm.s.worst_ms = int(took * 1000)
            frame = frame[:length]
            self._ret_submit(conn, seq, 0, len(frame), frame)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--vid", type=lambda s: int(s, 16), default=0x1430)
    ap.add_argument("--pid", type=lambda s: int(s, 16), default=0x1F17)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--status-ms", type=float, default=4.0)
    ap.add_argument("--child", action="store_true", help="exit when stdin closes")
    args = ap.parse_args(argv)
    keep_timing(HIGH)
    try:
        bridge = Bridge(SharedPortal(), args.vid, args.pid, args.port, args.status_ms / 1000)
    except OSError as e:
        print(f"ERROR cannot listen on 127.0.0.1:{args.port}: {e}", flush=True)
        return 1
    if args.child:
        def follow_parent():
            while sys.stdin.buffer.read(1):
                pass
            bridge.shm.s.client_pid = 0
            os._exit(0)
        threading.Thread(target=follow_parent, daemon=True).start()
    print("READY", flush=True)
    bridge.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
