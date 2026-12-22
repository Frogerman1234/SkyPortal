"""Python mirror of native/shared_portal.h (ctypes + mmap). Keep the two in step.

Single 32-bit aligned stores through ctypes compile to one MOV, and x86-64 keeps
stores in order, so writing the payload first and the counter second is a correct
publish. This is x86-64 only, like Xenia itself.
"""
from __future__ import annotations

import ctypes as C
import mmap
import os
import sys

MAPPING_NAME = "Local\\SkyPortalShm_v1"
MAGIC = 0x50594B53
VERSION = 1
FRAME_SIZE = 0x20
RING_SLOTS = 256
RING_MASK = RING_SLOTS - 1
TOTAL_SIZE = 0x4400
U32 = 0xFFFFFFFF

Frame = C.c_uint8 * FRAME_SIZE


class SharedPortalStruct(C.LittleEndianStructure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [
        ("magic", C.c_uint32),
        ("version", C.c_uint32),
        ("connected", C.c_uint32),
        ("mode", C.c_uint32),
        ("heartbeat", C.c_uint32),
        ("seq_offset", C.c_uint32),
        ("pad0", C.c_uint8 * (0x40 - 0x18)),
        ("out_head", C.c_uint32),
        ("pad1", C.c_uint8 * 0x3C),
        ("out_tail", C.c_uint32),
        ("pad2", C.c_uint8 * 0x3C),
        ("in_head", C.c_uint32),
        ("pad3", C.c_uint8 * 0x3C),
        ("in_tail", C.c_uint32),
        ("pad4", C.c_uint8 * 0x3C),
        ("status_index", C.c_uint32),
        ("pad5", C.c_uint8 * 0x3C),
        ("status_polls", C.c_uint32),
        ("out_dropped", C.c_uint32),
        ("client_pid", C.c_uint32),
        ("late_count", C.c_uint32),
        ("worst_ms", C.c_uint32),
        ("pad6", C.c_uint8 * (0x200 - 0x194)),
        ("status", Frame * 2),
        ("pad7", C.c_uint8 * (0x400 - 0x240)),
        ("out_ring", Frame * RING_SLOTS),
        ("in_ring", Frame * RING_SLOTS),
    ]


assert C.sizeof(SharedPortalStruct) == TOTAL_SIZE


def _open_mapping() -> mmap.mmap:
    path = os.environ.get("SKYPORTAL_SHM_FILE")  # tests on non-Windows hosts
    if path:
        with open(path, "a+b") as f:
            f.truncate(TOTAL_SIZE)
            return mmap.mmap(f.fileno(), TOTAL_SIZE)
    if sys.platform != "win32":
        raise OSError("named shared memory needs Windows (or set SKYPORTAL_SHM_FILE)")
    return mmap.mmap(-1, TOTAL_SIZE, tagname=MAPPING_NAME)


def _pad(data: bytes) -> bytes:
    return bytes(data[:FRAME_SIZE]).ljust(FRAME_SIZE, b"\0")


class SharedPortal:
    """One view of the mapping. Use the host_* methods in the app and the
    client_* methods in the bridge; mixing them would break the SPSC rule."""

    def __init__(self) -> None:
        self._map = _open_mapping()
        self.s = SharedPortalStruct.from_buffer(self._map)

    # ---- app side ------------------------------------------------------
    def host_init(self, seq_offset: int, status: bytes) -> None:
        s = self.s
        s.connected = 0
        s.version = VERSION
        s.seq_offset = seq_offset
        s.out_tail = s.out_head  # drop anything queued before we existed
        s.in_head = s.in_tail
        self.host_publish_status(status)
        s.magic = MAGIC
        s.connected = 1

    def host_close(self) -> None:
        self.s.connected = 0

    def host_pop(self) -> bytes | None:
        s = self.s
        tail = s.out_tail
        if s.out_head == tail:
            return None
        frame = bytes(s.out_ring[tail & RING_MASK])
        s.out_tail = (tail + 1) & U32
        return frame

    def host_push_reply(self, frame: bytes) -> bool:
        s = self.s
        head = s.in_head
        if (head - s.in_tail) & U32 >= RING_SLOTS:
            return False
        C.memmove(s.in_ring[head & RING_MASK], _pad(frame), FRAME_SIZE)
        s.in_head = (head + 1) & U32
        return True

    def host_drop_replies(self) -> None:
        """Forget stale replies. Rewinds only our own counter, and only when no
        client is attached, so it cannot race a pop."""
        if not self.s.client_pid:
            self.s.in_head = self.s.in_tail

    def host_publish_status(self, frame: bytes) -> None:
        s = self.s
        index = (s.status_index + 1) & U32
        C.memmove(s.status[index & 1], _pad(frame), FRAME_SIZE)
        s.status_index = index

    # ---- client side (same logic as the inline functions in the header) --
    def client_ready(self) -> bool:
        s = self.s
        return s.magic == MAGIC and s.version == VERSION and s.connected != 0

    def client_push(self, frame: bytes) -> bool:
        s = self.s
        head = s.out_head
        if (head - s.out_tail) & U32 >= RING_SLOTS:
            s.out_dropped = (s.out_dropped + 1) & U32
            return False
        C.memmove(s.out_ring[head & RING_MASK], _pad(frame), FRAME_SIZE)
        s.out_head = (head + 1) & U32
        return True

    def client_pop_reply(self) -> bytes | None:
        s = self.s
        tail = s.in_tail
        if s.in_head == tail:
            return None
        frame = bytes(s.in_ring[tail & RING_MASK])
        s.in_tail = (tail + 1) & U32
        return frame

    def client_status(self) -> bytes:
        s = self.s
        out = bytearray(FRAME_SIZE)
        for _ in range(4):
            index = s.status_index
            out[:] = bytes(s.status[index & 1])
            if s.status_index == index:
                break
        polls = (s.status_polls + 1) & U32
        out[s.seq_offset & (FRAME_SIZE - 1)] = polls & 0xFF
        s.status_polls = polls
        return bytes(out)

    def client_read(self) -> bytes:
        return self.client_pop_reply() or self.client_status()
