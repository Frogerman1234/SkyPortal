"""The emulated portal: slot state machine plus command handlers. Pure logic,
owned by the worker thread; nothing here blocks."""
from __future__ import annotations

from collections import deque

from . import protocol as P

# How many S polls Xenia must see each state for. A swap is therefore
# present -> removed -> empty -> arrived -> present, never an in-place change.
REMOVED_POLLS = 2
EMPTY_POLLS = 6
ARRIVED_POLLS = 8


class _Slot:
    def __init__(self) -> None:
        self.figure = None
        self.pending = None
        self.state = P.EMPTY
        self.left = 0  # polls left in the current transient state
        self.queue: deque = deque()

    def begin(self, *phases) -> None:
        self.queue = deque(phases)
        self._next()

    def _next(self) -> None:
        self.state, self.left = self.queue.popleft()

    @property
    def busy(self) -> bool:
        return self.left > 0

    def arrive(self, figure) -> None:
        self.figure, self.pending = figure, None
        self.begin((P.ARRIVED, ARRIVED_POLLS), (P.PRESENT, 0))

    def leave(self) -> None:
        self.figure = None
        self.begin((P.REMOVED, REMOVED_POLLS), (P.EMPTY, EMPTY_POLLS), (P.EMPTY, 0))

    def advance(self, polls: int) -> None:
        if self.left <= 0:
            return
        self.left -= polls
        if self.left <= 0:
            # Polls never carry over, so each state gets its full count.
            self._next()
            if self.state == P.EMPTY and self.left <= 0 and self.pending is not None:
                self.arrive(self.pending)


class VirtualPortal:
    def __init__(self, portal_id: bytes) -> None:
        self.portal_id = portal_id
        self.slots = [_Slot() for _ in range(P.MAX_SLOTS)]
        self.active = False
        self.rgb = (0, 0, 0)

    # ---- figures -------------------------------------------------------
    def place(self, index: int, figure) -> None:
        slot = self.slots[index]
        for i, other in enumerate(self.slots):  # one toy cannot be in two places
            if i != index and figure in (other.figure, other.pending):
                self.remove(i)
                if slot.figure is None and not slot.busy:  # let the old slot clear first
                    slot.begin((P.EMPTY, REMOVED_POLLS + EMPTY_POLLS), (P.EMPTY, 0))
        if slot.figure is figure:
            slot.pending = None
            return
        if slot.figure is not None:
            slot.leave()
        if slot.busy:
            slot.pending = figure
        else:
            slot.arrive(figure)

    def remove(self, index: int) -> None:
        slot = self.slots[index]
        slot.pending = None
        if slot.figure is not None:
            slot.leave()

    def shown(self, index: int):
        """The figure the user should see in a slot, including one on its way."""
        slot = self.slots[index]
        return slot.pending or slot.figure

    def reannounce(self) -> None:
        for slot in self.slots:
            if slot.figure is not None:
                slot.arrive(slot.figure)

    def advance(self, polls: int) -> None:
        for slot in self.slots:
            slot.advance(polls)

    @property
    def busy(self) -> bool:
        return any(s.busy for s in self.slots)

    def word(self) -> int:
        return P.pack_slots(s.state for s in self.slots)

    # ---- commands ------------------------------------------------------
    def handle(self, msg: bytes) -> bytes | None:
        """Returns the reply message, or None for commands without one."""
        cmd = msg[0]
        if cmd in b"QW":
            return self._block(msg)
        if cmd == ord("R"):
            self.active = False
            return b"R" + self.portal_id
        if cmd == ord("A"):
            on = msg[1] != 0
            if on and not self.active:
                self.reannounce()
            self.active = on
            return bytes((cmd, msg[1], 0xFF, 0x77))
        if cmd == ord("C"):
            self.rgb = tuple(msg[1:4])
        elif cmd == ord("J"):
            return b"J"
        elif cmd == ord("M"):  # speaker query: answer, but play nothing
            return bytes((cmd, msg[1], 0x00, 0x19))
        return None  # C, L, S, V and speaker audio need no answer

    def _block(self, msg: bytes) -> bytes:
        cmd, index, block = msg[0], P.slot_of(msg[1]), msg[2]
        slot = self.slots[index]
        if slot.figure is None or block >= P.BLOCKS:
            return bytes((cmd, index, block))
        head = bytes((cmd, 0x10 | index, block))
        if cmd == ord("Q"):
            return head + slot.figure.read_block(block)
        slot.figure.write_block(block, msg[3:3 + P.BLOCK_SIZE])
        return head
