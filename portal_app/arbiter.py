"""Man-in-the-middle logic for a physical portal. Pure logic, no USB and no
threads: messages and a clock go in, messages to forward come out.

Every request with a reply is remembered with its owner, so a reply to one of our
own reads is swallowed and never reaches Xenia. Our reads only go out while Xenia
has no Q/W in flight and has been quiet for QUIET_S.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from . import protocol as P

QUIET_S = 0.25
TIMEOUT_S = 0.5
LATE_S = 2.0  # keep swallowing a very late answer to our own request this long
MAX_TRIES = 6

_REPLIES = frozenset(b"RAQWJM")


@dataclass
class _Pending:
    key: tuple
    ours: bool
    at: float


@dataclass
class PhysicalFigure:
    char_id: int | None = None
    variant: int | None = None
    block2: bytes | None = None
    failed: bool = False


def _key(msg: bytes) -> tuple:
    if msg[0] in b"QW":
        return (msg[0], P.slot_of(msg[1]), msg[2])
    return (msg[0],)


class Arbiter:
    def __init__(self, rgb=(0, 0, 0)) -> None:
        self.rgb = rgb
        self.figures: dict[int, PhysicalFigure] = {}
        self.states = [P.EMPTY] * P.MAX_SLOTS
        self._pending: list[_Pending] = []
        self._late: list[_Pending] = []
        # Bring the portal up ourselves: Xenia may have done so before plug-in.
        self._ours: deque = deque([(b"R\0", 0), (b"A\x01", 0), (b"C" + bytes(rgb), 0)])
        self._last_xenia = float("-inf")
        self._current: tuple | None = None  # (msg, tries) of our request in flight

    # ---- Xenia -> portal -------------------------------------------------
    def from_xenia(self, msg: bytes, now: float) -> list[bytes]:
        cmd = msg[0]
        if cmd == ord("C"):
            self.rgb = tuple(msg[1:4])
        if cmd in b"QW":
            self._last_xenia = now
        if cmd in b"RA":  # the game runs its own handshake, so drop ours
            self._ours = deque(i for i in self._ours if i[0][0] not in b"RA")
        if cmd in _REPLIES:
            key = _key(msg)
            for p in self._pending:
                if p.ours and p.key == key and cmd != ord("W"):
                    # Same request already on the wire: let Xenia have that answer.
                    p.ours, p.at = False, now
                    self._current = None
                    return []
            self._pending.append(_Pending(key, False, now))
        return [msg]

    # ---- portal -> Xenia -------------------------------------------------
    def from_portal(self, msg: bytes, now: float) -> list[bytes]:
        """Replies to pass on. S messages update .states and return nothing."""
        if msg[0] == ord("S"):
            self._status(int.from_bytes(msg[1:5], "little"))
            return []
        key = _key(msg)
        if msg[0] == ord("Q"):
            self._learn(key[1], msg)
        for p in self._pending:
            if p.key == key:
                self._pending.remove(p)
                if not p.ours:
                    return [msg]
                self._finish(msg)
                return []
        for p in self._late:
            if p.key == key:
                self._late.remove(p)
                return []
        return [msg]

    def _status(self, word: int) -> None:
        new = P.unpack_slots(word)
        for i, (old, st) in enumerate(zip(self.states, new)):
            if st in (P.EMPTY, P.REMOVED, P.ARRIVED) and st != old:
                self.figures.pop(i, None)
                self._ours = deque(x for x in self._ours
                                   if x[0][0] != ord("Q") or P.slot_of(x[0][1]) != i)
            if st == P.PRESENT and i not in self.figures:
                self.figures[i] = PhysicalFigure()
                for block in (1, 2):
                    self._ours.append((bytes((ord("Q"), 0x10 | i, block)), 0))
        self.states = new

    def _learn(self, slot: int, msg: bytes) -> None:
        """Read identity from any good Q reply, ours or Xenia's."""
        fig = self.figures.get(slot)
        if fig is None or not msg[1] & 0x10:
            return
        data = msg[3:19]
        if msg[2] == 1:
            fig.char_id = int.from_bytes(data[0:2], "little")
            fig.variant = int.from_bytes(data[12:14], "little")
            fig.failed = False
        elif msg[2] == 2:
            fig.block2 = bytes(data)

    def _finish(self, msg: bytes) -> None:
        current, self._current = self._current, None
        if current and msg[0] == ord("Q") and not msg[1] & 0x10:
            self._retry(*current)

    def _retry(self, msg: bytes, tries: int) -> None:
        if msg[0] != ord("Q"):
            return
        slot = P.slot_of(msg[1])
        if slot not in self.figures:
            return
        if tries + 1 >= MAX_TRIES:
            self.figures[slot].failed = True
            return
        # Wired portals want 0x20+slot for some first reads; alternate the two.
        self._ours.append((bytes((msg[0], (msg[1] ^ 0x30) & 0x3F, msg[2])), tries + 1))

    # ---- housekeeping ----------------------------------------------------
    def tick(self, now: float) -> list[bytes]:
        """Expire lost requests and maybe issue one of ours."""
        self._late = [p for p in self._late if now - p.at < LATE_S]
        for p in [p for p in self._pending if now - p.at > TIMEOUT_S]:
            self._pending.remove(p)
            if p.ours:
                self._late.append(p)
                current, self._current = self._current, None
                if current:
                    self._retry(*current)
        if not self._ours or self._current or now - self._last_xenia < QUIET_S:
            return []
        if any(not p.ours and p.key[0] in b"QW" for p in self._pending):
            return []
        msg, tries = self._ours.popleft()
        if msg[0] == ord("Q"):
            fig = self.figures.get(P.slot_of(msg[1]))
            known = fig and (fig.char_id if msg[2] == 1 else fig.block2)
            if fig is None or known is not None:
                return []  # gone, or already learned from Xenia's own read
        if msg[0] in _REPLIES:
            self._pending.append(_Pending(_key(msg), True, now))
            self._current = (msg, tries)
        return [msg]


class StatusPacer:
    """Shows a series of slot words one at a time, each for at least min_polls
    polls, so a one-frame removed/arrived pulse is never overwritten unseen."""

    def __init__(self, word: int = 0, min_polls: int = 2) -> None:
        self.word = word
        self.min_polls = min_polls
        self._queue: deque = deque()
        self._seen = 0

    def push(self, word: int) -> None:
        if word != (self._queue[-1] if self._queue else self.word):
            if len(self._queue) >= 32:  # Xenia is not looking; keep only the latest
                self._queue.clear()
            self._queue.append(word)

    def clear_out(self) -> None:
        """Queue 'everything was taken off the portal'."""
        last = P.unpack_slots(self._queue[-1] if self._queue else self.word)
        self.push(P.pack_slots(P.REMOVED if s & 1 else P.EMPTY for s in last))
        self.push(0)

    def advance(self, polls: int) -> None:
        self._seen += polls
        if self._queue and self._seen >= self.min_polls:
            self.word = self._queue.popleft()
            self._seen = 0

    @property
    def draining(self) -> bool:
        """True until the final queued word has been shown long enough."""
        return bool(self._queue) or self._seen < self.min_polls
