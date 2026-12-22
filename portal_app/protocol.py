"""Portal of Power wire format.

A wired Xbox 360 portal exchanges 32-byte frames: the two bytes 0B 14, then a
30-byte zero-padded message whose first byte is the command letter. Trap Team
speaker audio uses 0B 17 instead. Everything above this module works on the bare
message, so a host that sends messages without the header is handled too.

Messages (offsets inside the message)
  R            -> R id...                    reset, portal identifies itself
  A on         -> A on FF 77                 activate
  C r g b                                    ring colour, no reply
  Q slot block -> Q slot|10 block data[16]   read; slot byte lacks 0x10 if empty
  W slot block data[16] -> W slot|10 block   write
  J ...        -> J                          Trap Team light sync
  M x          -> M x 00 19                  speaker firmware query
  L ...                                      Trap Team side lights, no reply
  (idle)       -> S bits[4] seq active       2 bits per slot
"""
from __future__ import annotations

from dataclasses import dataclass

FRAME_SIZE = 32
HEADER = b"\x0b\x14"
AUDIO_HEADER = b"\x0b\x17"
COMMANDS = frozenset(b"RACQWJLMSV")

EMPTY, PRESENT, REMOVED, ARRIVED = 0, 1, 2, 3
MAX_SLOTS = 16

BLOCK_SIZE = 16
BLOCKS = 64
FIGURE_SIZE = BLOCK_SIZE * BLOCKS


@dataclass(frozen=True)
class Parsed:
    kind: str  # "msg", "audio" or "unknown"
    msg: bytes
    headered: bool


def parse(frame: bytes) -> Parsed:
    if frame[:2] == HEADER:
        return Parsed("msg", frame[2:], True)
    if frame[:2] == AUDIO_HEADER:
        return Parsed("audio", frame[2:], True)
    if frame and frame[0] in COMMANDS:
        return Parsed("msg", frame, False)
    return Parsed("unknown", frame, False)


def build(msg: bytes, headered: bool = True) -> bytes:
    raw = HEADER + msg if headered else msg
    return raw[:FRAME_SIZE].ljust(FRAME_SIZE, b"\0")


def seq_offset(headered: bool = True) -> int:
    return 7 if headered else 5


def pack_slots(states) -> int:
    word = 0
    for i, st in enumerate(states):
        word |= (st & 3) << (2 * i)
    return word


def unpack_slots(word: int) -> list[int]:
    return [(word >> (2 * i)) & 3 for i in range(MAX_SLOTS)]


def status_msg(word: int) -> bytes:
    # Byte 6 stays 1: Trap Team restarts its handshake if it sees "inactive".
    return b"S" + word.to_bytes(4, "little") + b"\x00\x01"


def slot_of(byte: int) -> int:
    """Slots arrive as 0x10+n, or 0x20+n for the first read on wired portals."""
    return byte & 0x0F


def crc16(data: bytes) -> int:
    """CRC-16/CCITT-FALSE, used by the figure header."""
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return crc
