"""1,024-byte figure images and their asynchronous storage.

The packet loop only touches Figure.read_block / write_block, which work on
memory. Every disk access happens on the caller of load() (a pool thread) or on
the flush thread.
"""
from __future__ import annotations

import logging
import os
import secrets
import threading
from pathlib import Path

from .protocol import BLOCK_SIZE, BLOCKS, FIGURE_SIZE, crc16

log = logging.getLogger(__name__)


def blank_image(char_id: int, variant: int, uid: bytes | None = None) -> bytes:
    """A factory-fresh figure: unique UID, header with CRC, sector trailers."""
    img = bytearray(FIGURE_SIZE)
    while uid is None or uid[0] in (0x00, 0x08, 0x88):  # reserved first bytes
        uid = secrets.token_bytes(4)
    img[0:4] = uid
    img[4] = uid[0] ^ uid[1] ^ uid[2] ^ uid[3]
    img[5:8] = b"\x81\x01\x0f"
    img[0x10:0x12] = char_id.to_bytes(2, "little")
    img[0x1C:0x1E] = variant.to_bytes(2, "little")
    img[0x1E:0x20] = crc16(img[:0x1E]).to_bytes(2, "little")
    img[0x36:0x3A] = b"\x0f\x0f\x0f\x69"  # sector 0 is read-only
    for sector in range(1, 16):
        img[sector * 0x40 + 0x36: sector * 0x40 + 0x3A] = b"\x7f\x0f\x08\x69"
    return bytes(img)


class Figure:
    def __init__(self, key: str, image: bytes) -> None:
        if len(image) != FIGURE_SIZE:
            raise ValueError(f"figure image must be {FIGURE_SIZE} bytes, got {len(image)}")
        self.key = key
        self._data = bytearray(image)
        self._lock = threading.Lock()  # held for a memcpy at most, never for I/O
        self._revision = 0
        self._saved = 0

    @property
    def char_id(self) -> int:
        return int.from_bytes(self._data[0x10:0x12], "little")

    @property
    def variant(self) -> int:
        return int.from_bytes(self._data[0x1C:0x1E], "little")

    @property
    def dirty(self) -> bool:
        return self._revision != self._saved

    def read_block(self, block: int) -> bytes:
        with self._lock:
            return bytes(self._data[block * BLOCK_SIZE:(block + 1) * BLOCK_SIZE])

    def write_block(self, block: int, data: bytes) -> None:
        if block == 0 or not 0 <= block < BLOCKS or len(data) != BLOCK_SIZE:
            return  # block 0 holds the UID and is read-only on a real tag
        with self._lock:
            start = block * BLOCK_SIZE
            if self._data[start:start + BLOCK_SIZE] != data:
                self._data[start:start + BLOCK_SIZE] = data
                self._revision += 1

    def snapshot(self) -> tuple[int, bytes]:
        with self._lock:
            return self._revision, bytes(self._data)

    def mark_saved(self, revision: int) -> None:
        self._saved = revision


class FigureStore:
    """One <id>_<variant>.bin per character. A live Figure is shared, so putting
    a figure back always shows the latest writes, flushed or not."""

    def __init__(self, folder: Path, interval: float = 2.0, on_error=None) -> None:
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.interval = interval
        self.on_error = on_error or (lambda text: None)
        self._live: dict[str, Figure] = {}
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def path(self, key: str) -> Path:
        return self.folder / f"{key}.bin"

    def load(self, entry) -> Figure:
        """Blocking; call from a pool thread. Creates the figure on first use."""
        with self._lock:
            fig = self._live.get(entry.key)
            if fig:
                return fig
            path = self.path(entry.key)
            if path.exists():
                image = path.read_bytes()
                if len(image) != FIGURE_SIZE:
                    raise ValueError(f"{path.name} is damaged ({len(image)} bytes, expected "
                                     f"{FIGURE_SIZE}). Restore {path.name}.bak or delete it.")
            else:
                image = blank_image(entry.id, entry.variant)
                self._write(path, image)
            fig = self._live[entry.key] = Figure(entry.key, image)
            return fig

    @staticmethod
    def _write(path: Path, image: bytes) -> None:
        """Write aside, keep the previous version as .bak, then swap in."""
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "wb") as f:
            f.write(image)
            f.flush()
            os.fsync(f.fileno())
        if path.exists():
            path.with_name(path.name + ".bak").write_bytes(path.read_bytes())
        os.replace(tmp, path)

    def flush(self) -> bool:
        """Save dirty figures. A failed figure stays dirty and is retried."""
        ok = True
        with self._flush_lock:
            for fig in list(self._live.values()):
                if not fig.dirty:
                    continue
                revision, image = fig.snapshot()
                try:
                    self._write(self.path(fig.key), image)
                    fig.mark_saved(revision)
                except OSError as e:
                    ok = False
                    log.warning("could not save %s: %s", fig.key, e)
                    self.on_error(f"Could not save {fig.key}.bin: {e}. Retrying.")
        return ok

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="figure-flush", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self.flush()

    def stop(self) -> bool:
        self._stop.set()
        if self._thread:
            self._thread.join()
        return self.flush()
