"""Speaks raw USB/IP to the bridge the way usbip-win2 and Canary's libusb would."""
import os
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from portal_app import protocol as P
from portal_app.config import Config
from portal_app.controller import Controller

ROOT = Path(__file__).resolve().parent.parent


class Host:
    def __init__(self, port):
        self.port, self.seq = port, 0

    def op(self, code, extra=b""):
        self.s = socket.create_connection(("127.0.0.1", self.port))
        self.s.sendall(struct.pack(">HHI", 0x0111, code, 0) + extra)

    def recv(self, n):
        data = b""
        while len(data) < n:
            part = self.s.recv(n - len(data))
            assert part, "bridge closed the connection"
            data += part
        return data

    def attach(self):
        self.op(0x8003, b"1-1".ljust(32, b"\0"))
        assert struct.unpack(">HHI", self.recv(8)) == (0x0111, 3, 0)
        return self.recv(312)

    def submit(self, ep, direction, length, setup=bytes(8), data=b""):
        self.seq += 1
        self.s.sendall(struct.pack(">IIIIIIiiii", 1, self.seq, 0x10001, direction, ep, 0,
                                   length, 0, 0, 0) + setup + data)
        return self.seq

    def result(self, inbound):
        cmd, seq, _, _, _, status, actual = struct.unpack(">IIIIIii", self.recv(48)[:28])
        if cmd == 4:
            return cmd, seq, status, b""
        assert cmd == 3
        return cmd, seq, status, self.recv(actual) if inbound and actual else b""

    def control_in(self, *setup):
        raw = struct.pack("<BBHHH", *setup)
        self.submit(0, 1, setup[-1], raw)
        _, _, status, data = self.result(True)
        return data if status == 0 else status

    def write(self, msg):
        self.submit(2, 0, 32, data=P.build(msg))
        assert self.result(False)[2] == 0

    def read(self):
        self.submit(1, 1, 32)
        _, _, status, data = self.result(True)
        assert status == 0 and len(data) == 32 and data[:2] == b"\x0b\x14"
        return data

    def ask(self, msg):
        self.write(msg)
        for _ in range(500):
            f = self.read()
            if f[2] == msg[0]:
                return f
        raise AssertionError("no reply")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def rig(shm_file, tmp_path):
    messages = []
    ctl = Controller(tmp_path / "home", messages.append, monitor=False, log_folder=tmp_path / "logs")
    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "portal_app.usbip_bridge", "--child", "--port",
                             str(port)], cwd=ROOT, env=dict(os.environ), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "READY"
    yield ctl, Host(port), messages, proc
    ctl.shutdown()
    proc.stdin.close()
    proc.wait(5)  # the bridge follows its parent
    proc.stdout.close()


def test_enumeration(rig):
    _, host, _, _ = rig
    host.op(0x8005)
    assert struct.unpack(">HHII", host.recv(12)) == (0x0111, 5, 0, 1)
    host.recv(312 + 4)
    record = host.attach()
    assert record[256:259] == b"1-1" and record[300:304] == b"\x14\x30\x1f\x17"
    dev = host.control_in(0x80, 6, 0x0100, 0, 18)
    assert dev[8:12] == b"\x30\x14\x17\x1f"
    cfg = host.control_in(0x80, 6, 0x0200, 0, 255)
    assert len(cfg) == int.from_bytes(cfg[2:4], "little") == 32
    assert cfg[20] == 0x81 and cfg[27] == 0x02 and cfg[14] == 0xFF
    assert host.control_in(0x80, 6, 0x0600, 0, 10) == -32  # full speed: no qualifier
    msft = host.control_in(0x80, 6, 0x03EE, 0, 255)
    assert len(msft) == 18 and msft[2:16].decode("utf-16-le") == "MSFT100"
    compat = host.control_in(0xC0, msft[16], 0, 4, 255)
    assert len(compat) == int.from_bytes(compat[:4], "little") == 40
    assert compat[18:24] == b"WINUSB"
    props = host.control_in(0xC1, msft[16], 0, 5, 0x400)
    assert len(props) == int.from_bytes(props[:4], "little")
    assert "DeviceInterfaceGUIDs" in props[18:].decode("utf-16-le", "ignore")


def test_play_a_game(rig):
    ctl, host, messages, _ = rig
    ctl.set_profile("swap")
    host.attach()
    assert host.ask(b"R\0")[3:5] == b"\x02\x03"
    assert host.ask(b"A\x01")[3:6] == b"\x01\xff\x77"
    top, bottom = ctl.catalog.by_key["02004_08192"], ctl.catalog.by_key["01009_08192"]
    ctl.assign_seat(0, [top, bottom])
    assert ctl.use_seat(0)

    def until(word):
        seen = []
        for _ in range(2000):
            f = host.read()
            if f[2] == 0x53 and (not seen or seen[-1] != f[3]):
                seen.append(f[3])
                if f[3] == word:
                    return seen
        raise AssertionError(seen)
    until(0b0101)  # both halves present, in their own slots
    assert host.ask(b"Q\x10\x01")[5:7] == (2004).to_bytes(2, "little")
    assert host.ask(b"Q\x21\x01")[5:7] == (1009).to_bytes(2, "little")
    assert host.ask(b"W\x11\x08" + b"saved by a game!")[3:5] == b"\x11\x08"

    other = ctl.catalog.by_key["01002_08192"]
    ctl.place(other, 1)  # swap only the bottom
    seen = []
    for _ in range(2000):
        f = host.read()
        if f[2] == 0x53:
            assert f[3] & 3 == 1  # the top never moves
            s = f[3] >> 2 & 3
            if not seen or seen[-1] != s:
                seen.append(s)
            if seen[-1] == 1 and 3 in seen:
                break
    assert seen[-4:] == [2, 0, 3, 1]
    assert host.ask(b"Q\x11\x01")[5:7] == (1002).to_bytes(2, "little")

    ctl.place(ctl.catalog.by_key["00016_00000"], 0)  # Spyro is no Swapper: bottom leaves
    assert set(ctl.placed) == {0}
    assert ctl.place(ctl.catalog.by_key["00210_12290"]) is None and "does not work" in messages[-1]
    assert ctl.store.path("01009_08192").exists()
    time.sleep(2.5)  # background flush, nobody asked for it
    assert ctl.store.path("01009_08192").read_bytes()[128:144] == b"saved by a game!"
    assert Config.load(ctl.home / "settings.json").seats[0] == [top.key, bottom.key]


def test_unlink_and_reattach(rig):
    ctl, host, _, _ = rig
    host.attach()
    ctl.worker.shm.s.connected = 0  # app not ready: reads stay pending, no error
    seq = host.submit(1, 1, 32)
    host.seq += 1
    host.s.sendall(struct.pack(">IIIIII24x", 2, host.seq, 0, 0, 0, seq))
    assert host.result(False)[:3] == (4, host.seq, -104)
    ctl.worker.shm.s.connected = 1
    host.read()
    host.s.close()
    host.attach()
    host.read()


def test_latency(rig):
    _, host, _, _ = rig
    host.attach()
    host.ask(b"R\0")
    times = []
    for _ in range(300):
        t = time.perf_counter()
        host.read()
        times.append(time.perf_counter() - t)
    times.sort()
    assert times[150] < 0.02 and times[-3] < 0.1  # Canary gives up after 100 ms
