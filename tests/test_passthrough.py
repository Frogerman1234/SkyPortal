import queue
import threading
import time
from collections import deque

from conftest import wait_for

from portal_app import protocol as P
from portal_app.arbiter import Arbiter, StatusPacer
from portal_app.catalog import Catalog
from portal_app.figures import Figure, blank_image
from portal_app.physical import HotplugMonitor, PhysicalLink
from portal_app.shared_portal import SharedPortal
from portal_app.virtual_portal import VirtualPortal
from portal_app.worker import PASSTHROUGH, VIRTUAL, PortalWorker


class FakePortal:
    """Acts like a pyusb device wrapping a portal with figures on it."""
    idVendor, idProduct, bcdDevice = 0x1430, 0x1F17, 0x0100

    def __init__(self):
        self.vp = VirtualPortal(b"\x02\x03")
        self.replies = deque()
        self.log = []
        self.gone = False
        self.lock = threading.Lock()

    def read(self, ep, size, timeout):
        assert ep == 0x81 and size == 32
        time.sleep(0.002)
        if self.gone:
            raise OSError(19, "no such device")
        with self.lock:
            if self.replies:
                return self.replies.popleft()
            self.vp.advance(1)
            return P.build(P.status_msg(self.vp.word()))

    def write(self, ep, frame, timeout):
        assert ep == 0x02 and len(frame) == 32
        with self.lock:
            self.log.append(frame)
            parsed = P.parse(frame)
            if parsed.kind == "msg" and (r := self.vp.handle(parsed.msg)) is not None:
                self.replies.append(P.build(r))


def pad(m):
    return m.ljust(30, b"\0")


def ready_arbiter():
    """An arbiter past its handshake, with a figure in slot 0."""
    arb = Arbiter()
    now = 0.0
    for reply in (b"R\x02\x03", b"A\x01\xff\x77", None):
        assert len(arb.tick(now)) == 1
        if reply:
            assert arb.from_portal(pad(reply), now) == []  # ours, swallowed
    arb.from_portal(pad(P.status_msg(1)), now)
    return arb


def test_own_reads_are_swallowed_and_identify_the_figure():
    arb = ready_arbiter()
    image = blank_image(1004, 8192)
    for block in (1, 2):
        assert arb.tick(0)[0][:3] == bytes((0x51, 0x10, block))
        assert arb.tick(0) == []  # one at a time
        assert arb.from_portal(pad(bytes((0x51, 0x10, block)) + image[block * 16:block * 16 + 16]), 0) == []
    f = arb.figures[0]
    assert (f.char_id, f.variant, f.block2) == (1004, 8192, bytes(16))
    assert arb.tick(0) == []


def test_ui_reads_wait_for_xenia():
    arb = ready_arbiter()
    q = pad(b"Q\x10\x05")
    assert arb.from_xenia(q, 1.0) == [q]
    assert arb.tick(1.1) == []
    assert arb.from_portal(q, 1.1) == [q]  # Xenia's own reply passes
    assert arb.tick(1.2) == []  # still inside the quiet period
    assert arb.tick(1.3)[0][:3] == b"Q\x10\x01"


def test_same_block_asked_by_both_gives_xenia_exactly_one_reply():
    arb = ready_arbiter()
    arb.tick(0)
    want = pad(b"Q\x20\x01")
    assert arb.from_xenia(want, 0.01) == []  # already on the wire
    reply = pad(b"Q\x10\x01" + blank_image(7, 0)[16:32])
    assert arb.from_portal(reply, 0.02) == [reply]
    assert arb.figures[0].char_id == 7  # and we learned from it


def test_lost_failed_and_late_replies():
    arb = ready_arbiter()
    assert arb.tick(0)[0][1] == 0x10
    assert arb.tick(0.6)[0][:3] == b"Q\x10\x02"  # block 1 timed out, requeued behind block 2
    assert arb.from_portal(pad(b"Q\x10\x01"), 0.7) == []  # late answer still swallowed
    now = 0.7
    for _ in range(40):
        for m in arb.tick(now):
            arb.from_portal(pad(bytes((0x51, 0, m[2]))), now)  # always "no figure"
        now += 0.01
    assert arb.figures[0].failed or arb.figures[0].char_id is not None


def test_pacer_shows_every_step():
    p = StatusPacer(1)
    p.push(2); p.push(0); p.push(3); p.push(1)
    seen = []
    for _ in range(12):
        seen.append(p.word)
        p.advance(1)
    assert [w for i, w in enumerate(seen) if i == 0 or w != seen[i - 1]] == [1, 2, 0, 3, 1]
    assert min(seen.count(w) for w in (2, 0, 3)) >= 2


def test_plug_in_play_unplug(shm_file):
    """Whole chain: hot-plug, relay, identify, LED, writes, unplug, fallback."""
    cat = Catalog()
    client = SharedPortal()
    worker = PortalWorker(SharedPortal(), b"\x01\x28")
    worker.start()
    bus = []
    events = queue.Queue()
    monitor = HotplugMonitor(worker.attach_link, lambda ids: events.put(ids), lambda t: None,
                             finder=lambda: list(bus), interval=0.01,
                             opener=lambda d: PhysicalLink(d, 0x81, 0x02))
    monitor.start()
    got = []
    stop = threading.Event()

    def xenia():
        while not stop.is_set():
            got.append(client.client_read())
            time.sleep(0.002)
    reader = threading.Thread(target=xenia)
    reader.start()

    def reply_to(cmd):
        n = len(got)
        client.client_push(P.build(cmd))
        return wait_for(lambda: next((f for f in got[n:] if f[2] == cmd[0]), None))

    try:
        assert reply_to(b"R\0")[3:5] == b"\x01\x28"
        reply_to(b"A\x01")
        virtual = Figure("00016_00000", blank_image(16, 0))
        worker.place(0, virtual)
        wait_for(lambda: got[-1][2:4] == b"S\x01")

        portal = FakePortal()
        real = Figure("real", blank_image(2004, 8192))
        portal.vp.place(2, real)
        bus.append(portal)
        view = wait_for(lambda: worker.view.mode == PASSTHROUGH and
                        worker.view.slots[2].variant is not None and worker.view)
        assert cat.identify(view.slots[2].char_id, view.slots[2].variant).name == "Blast"
        assert reply_to(b"R\0")[3:5] == b"\x02\x03"  # now the real portal's ID
        reply_to(b"A\x01")
        client.client_push(P.build(b"C\xff\x40\x00"))
        wait_for(lambda: worker.view.rgb == (255, 64, 0))
        audio = b"\x0b\x17" + bytes(range(30))
        client.client_push(audio)
        wait_for(lambda: audio in portal.log)
        wait_for(lambda: got[-1][2:4] == b"S\x10")
        # Heavy Xenia traffic: every reply is Xenia's own, exactly one each.
        n = len(got)
        for block in range(64):
            client.client_push(P.build(bytes((0x51, 0x12, block))))
        wait_for(lambda: sum(f[2] == 0x51 for f in got[n:]) >= 64)
        time.sleep(0.1)
        answers = [f for f in got[n:] if f[2] == 0x51]
        # Block 1 may come first if it answers a read we already had in flight.
        answers.sort(key=lambda f: f[4])
        assert [f[4] for f in answers] == list(range(64))
        assert b"".join(f[5:21] for f in answers) == real.snapshot()[1]
        assert reply_to(b"W\x12\x09" + b"z" * 16)[3:5] == b"\x12\x09"
        assert real.read_block(9) == b"z" * 16

        mark = len(got)
        bus.clear()
        portal.gone = True
        assert events.get(timeout=5) == (0x1430, 0x1F17)
        wait_for(lambda: worker.view.mode == VIRTUAL and got[-1][2:4] == b"S\x01")
        states = [f[3:7] for f in got[mark:] if f[2] == 0x53]
        runs = [s for i, s in enumerate(states) if i == 0 or s != states[i - 1]]
        assert runs[-4:] == [b"\x20\0\0\0", bytes(4), b"\x03\0\0\0", b"\x01\0\0\0"]
        assert virtual.read_block(1)[:2] == b"\x10\x00"
    finally:
        stop.set()
        reader.join()
        monitor.stop()
        worker.stop()
