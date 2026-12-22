"""The protocol worker: the only thread that touches portal state and the app
side of the shared memory. It never does disk or USB I/O; figures arrive already
loaded and the USB link has its own threads and queues.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass

from . import protocol as P
from .arbiter import Arbiter, StatusPacer
from . import packetlog as L
from .shared_portal import U32, SharedPortal
from .virtual_portal import VirtualPortal

log = logging.getLogger(__name__)

VIRTUAL, PASSTHROUGH = "virtual", "passthrough"
IDLE_STEP_S = 0.25  # with nobody polling, transitions advance on this clock


@dataclass(frozen=True)
class SlotView:
    state: int = P.EMPTY
    key: str | None = None  # virtual figure
    char_id: int | None = None  # physical figure
    variant: int | None = None
    unreadable: bool = False


@dataclass(frozen=True)
class PortalView:
    """Immutable snapshot for the UI."""
    mode: str = VIRTUAL
    rgb: tuple = (0, 0, 0)
    xenia_polling: bool = False
    dropped: int = 0
    slots: tuple = (SlotView(),) * P.MAX_SLOTS


class PortalWorker(threading.Thread):
    def __init__(self, shm: SharedPortal, portal_id: bytes, packets=None) -> None:
        super().__init__(name="portal-worker", daemon=True)
        self.shm = shm
        self.virtual = VirtualPortal(portal_id)
        self.view = PortalView()
        self.packets = packets or L.PacketLog(".")  # an unstarted log just drops
        self._handshaked = False  # the game finished a handshake
        self._late_seen = 0
        self._client = 0  # which bridge or DLL is attached
        self._commands: queue.SimpleQueue = queue.SimpleQueue()
        self._quit = threading.Event()
        self._link = None
        self._arbiter: Arbiter | None = None
        self._pacer: StatusPacer | None = None  # pass-through, and mode changes
        self._headered = True
        self._last_status = b""
        self._last_polls = shm.s.status_polls
        self._polled_at = self._stepped_at = float("-inf")
        shm.host_init(P.seq_offset(True), P.build(P.status_msg(0)))

    # ---- any thread ------------------------------------------------------
    def post(self, fn, *args) -> None:
        self._commands.put((fn, args))

    def place(self, index: int, figure) -> None:
        self.post(self.virtual.place, index, figure)

    def remove(self, index: int) -> None:
        self.post(self.virtual.remove, index)

    def set_portal_id(self, portal_id: bytes) -> None:
        self.post(setattr, self.virtual, "portal_id", portal_id)

    def attach_link(self, link) -> None:
        self.post(self._attach, link)

    def stop(self) -> None:
        self._quit.set()
        if self.is_alive():
            self.join()
        self.shm.host_close()

    # ---- worker thread ---------------------------------------------------
    def run(self) -> None:
        busy_until = 0.0
        while not self._quit.is_set():
            try:
                if self.step(time.perf_counter()):
                    busy_until = time.perf_counter() + 1.0
            except Exception:  # one bad frame must not kill the portal
                log.exception("portal worker step failed")
            time.sleep(0.001 if time.perf_counter() < busy_until else 0.004)

    def step(self, now: float) -> bool:
        """One pass. Returns True if Xenia or the portal was active."""
        shm = self.shm
        shm.s.heartbeat = (shm.s.heartbeat + 1) & U32
        while True:
            try:
                fn, args = self._commands.get_nowait()
            except queue.Empty:
                break
            fn(*args)
        if self._link and self._link.closed.is_set():
            self._detach()

        if shm.s.client_pid != self._client:
            self._client = shm.s.client_pid
            self._handshaked = False  # a fresh connection: the next reset is normal
        active = False
        for _ in range(256):
            frame = shm.host_pop()
            if frame is None:
                break
            active = True
            self._from_xenia(frame, now)
        if self._link:
            active |= self._from_link(now)
        active |= self._advance(now)
        self._publish(now)
        return active

    @property
    def _path(self) -> str:
        return L.PASSTHRU if self._link else L.VIRTUAL

    def _reply(self, msg: bytes, now: float) -> None:
        frame = P.build(msg, self._headered)
        self.packets.put(now, L.RX, self._path, frame)
        if not self.shm.host_push_reply(frame):
            log.warning("reply ring full; Xenia is not reading")

    def _from_xenia(self, frame: bytes, now: float) -> None:
        self.packets.put(now, L.TX, self._path, frame)
        parsed = P.parse(frame)
        if parsed.kind == "msg":
            if parsed.msg[0] == ord("R") and self._handshaked:
                self._handshaked = False
                self.packets.event(now, self._path,
                                   "Game reset the portal again. Expected after loading a game; "
                                   "in mid-play it means the game saw a disconnect")
            elif parsed.msg[0] == ord("A") and parsed.msg[1]:
                self._handshaked = True
        if parsed.kind == "msg" and parsed.headered != self._headered:
            self._headered = parsed.headered
            self.shm.s.seq_offset = P.seq_offset(parsed.headered)
        if self._link:
            if parsed.kind == "msg":
                for msg in self._arbiter.from_xenia(parsed.msg, now):
                    self._link.send(P.build(msg))
            else:
                self._link.send(frame, droppable=True)  # speaker audio, untouched
        elif parsed.kind == "msg":
            reply = self.virtual.handle(parsed.msg)
            if reply is not None:
                self._reply(reply, now)
        # Virtual mode: speaker audio is a deliberate no-op.

    def _from_link(self, now: float) -> bool:
        seen = False
        for _ in range(256):
            try:
                frame = self._link.inbox.get_nowait()
            except queue.Empty:
                break
            seen = True
            parsed = P.parse(frame)
            if parsed.kind != "msg":
                continue
            forward = self._arbiter.from_portal(parsed.msg, now)
            for msg in forward:
                self._reply(msg, now)
            if not forward and parsed.msg[0] != ord("S"):  # answer to our own read
                self.packets.put(now, L.INT, L.PASSTHRU, frame)
            if parsed.msg[0] == ord("S"):
                self._pacer.push(P.pack_slots(self._arbiter.states))
        for msg in self._arbiter.tick(now):
            self.packets.put(now, L.INT, L.PASSTHRU, P.build(msg))
            self._link.send(P.build(msg))
        return seen

    def _advance(self, now: float) -> bool:
        polls = self.shm.s.status_polls
        elapsed = (polls - self._last_polls) & U32
        self._last_polls = polls
        if elapsed:
            # The client serves S by itself; it tells us how often, not when.
            frame = bytearray(self._last_status)
            frame[P.seq_offset(self._headered)] = polls & 0xFF
            self.packets.put(now, L.RX, L.CACHED_S, bytes(frame), elapsed)
            late = self.shm.s.late_count
            if late > self._late_seen:
                self.packets.event(now, self._path, f"{late - self._late_seen} slow USB answers "
                                   f"(over 50 ms), worst {self.shm.s.worst_ms} ms")
            self._late_seen = late
            self._polled_at = self._stepped_at = now
        elif now - self._stepped_at >= IDLE_STEP_S:
            elapsed, self._stepped_at = 1000, now
        if elapsed:
            if self._pacer:
                self._pacer.advance(elapsed)
                if not self._link and not self._pacer.draining:
                    self._pacer = None
                    self.virtual.reannounce()  # virtual figures come back
            else:
                self.virtual.advance(elapsed)
        return now - self._polled_at < 1.0

    # ---- mode changes ----------------------------------------------------
    def _attach(self, link) -> None:
        if self._link:
            self._link.close()
        self._pacer = self._pacer or StatusPacer(self.virtual.word())
        self._pacer.clear_out()
        self._link, self._arbiter = link, Arbiter(self.virtual.rgb)
        self.shm.s.mode = 1

    def _detach(self) -> None:
        self.virtual.rgb = self._arbiter.rgb
        self.virtual.active = True  # the game already did its handshake
        self._pacer.clear_out()
        self._link = self._arbiter = None
        self.shm.s.mode = 0

    # ---- output ----------------------------------------------------------
    def _publish(self, now: float) -> None:
        word = self._pacer.word if self._pacer else self.virtual.word()
        frame = P.build(P.status_msg(word), self._headered)
        if frame != self._last_status:
            self.shm.host_publish_status(frame)
            self._last_status = frame

        states = P.unpack_slots(word)
        if self._link:
            figs = self._arbiter.figures
            slots = tuple(
                SlotView(st, None, figs[i].char_id, figs[i].variant, figs[i].failed)
                if i in figs else SlotView(st) for i, st in enumerate(states))
            view = PortalView(PASSTHROUGH, self._arbiter.rgb, now - self._polled_at < 1.0,
                              self.shm.s.out_dropped, slots)
        else:
            shown = [self.virtual.shown(i) for i in range(P.MAX_SLOTS)]
            slots = tuple(SlotView(st, f.key if f else None) for st, f in zip(states, shown))
            view = PortalView(VIRTUAL, self.virtual.rgb, now - self._polled_at < 1.0,
                              self.shm.s.out_dropped, slots)
        if view != self.view:
            self.view = view  # a single reference store, safe to read anywhere
